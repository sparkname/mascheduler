"""Unattended benchmark batch runner for Step 5 (§9.1–§9.5, §11, DoD).

One command:
    python benchmarks/run_all.py --suite all

Suites:
  - pilot       : 3 easy + 3 medium cases x 4 policies x 1 repeat = 24 runs
  - main        : 30 cases x 4 policies x repeat (default 3) = 360 runs
  - ablation    : A1..A4 on 15 representative cases x repeat (default 3) = 180 runs
                  (Ours is reused from main CSV by plot_results.py)
  - sensitivity : theta_cap in {0.2,0.4,0.6,0.8} and w_load in {0,0.15,0.25,0.35,0.5}
  - special     : HITL full-rerun vs local-resume + cache on/off engineering study
  - all         : main -> ablation -> sensitivity -> special (unattended, resumable)

Fairness guarantees (§9.1):
  - identical frozen DAG per case across all policies (Planner never called at batch time)
  - auto_hitl=False, cache_enabled=False for main/ablation/sensitivity
  - same model settings (temperature=0.2, thinking disabled by default config)
  - same instance pool (1 Planner, 1 Designer, 2 Coder, 1 Tester, 1 DocReviewer)
  - interleaved (case -> policy) order with per-repeat deterministic shuffle seed
  - sealed test_case.py is NEVER injected into any runtime prompt (terminal exam only)
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import csv
import hashlib
import json
import logging
import os
import random
import re
import signal
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

# interval_json can legitimately exceed Python's default 128 KiB CSV field limit.
csv.field_size_limit(16 * 1024 * 1024)

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
BENCH_DIR = REPO_ROOT / "benchmarks"
for p in (str(BACKEND_DIR), str(BENCH_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.agents.catalog import default_agent_specs  # noqa: E402
from app.agents.fault import set_fault  # noqa: E402
from app.benchmark.catalog import CASES, get_case  # noqa: E402
from app.benchmark.frozen import load_frozen_dag_spec_dict  # noqa: E402
from app.benchmark.service import ABLATION_SPECS  # noqa: E402
from app.core.config import TOKENLAB_CHAT_MODELS, AppSettings, get_settings  # noqa: E402
from app.db.crud import create_job  # noqa: E402
from app.db.models import AgentReputationRow, BenchmarkRun, Job, TaskNodeRow  # noqa: E402
from app.db.node_repo import row_to_node, upsert_node_state  # noqa: E402
from app.db.session import create_engine, create_redis_client, create_session_factory  # noqa: E402
from app.hitl.service import resume_node  # noqa: E402
from app.llm.deepseek_client import LLMClient  # noqa: E402
from app.llm.embedding import EmbeddingClient  # noqa: E402
from app.sandbox import SandboxRunner  # noqa: E402
from app.scheduler.allocator import build_agent_pool  # noqa: E402
from app.scheduler.engine import SchedulerEngine  # noqa: E402
from app.scheduler.presets import get_preset_dag  # noqa: E402
from app.schemas.api import ResumeRequest  # noqa: E402
from app.schemas.dag import JobStatus, NodeStatus  # noqa: E402

from run_metrics import collect_sealed_metrics, node_intervals_from_events  # noqa: E402
from scorer import SealedExamRunner  # noqa: E402

logger = logging.getLogger("run_all")

RESULTS_DIR = BENCH_DIR / "results"

ALL_CASE_IDS = [c["id"] for c in CASES]
PILOT_CASES = ["S01", "S02", "S05", "M01", "M04", "M06"]
# 15 representative cases: easy 4 + medium 6 + hard 5 (§9.2)
ABLATION_CASES = [
    "S01", "S02", "S05", "S06",
    "M01", "M02", "M04", "M06", "M07", "M10",
    "C01", "C02", "C05", "C08", "C10",
]
SENSITIVITY_CASES = list(ABLATION_CASES)
THETA_VALUES = (0.2, 0.4, 0.6, 0.8)
W_LOAD_VALUES = (0.0, 0.15, 0.25, 0.35, 0.5)
DEFAULT_W_CAP_SUM = 0.65  # w_cap(0.40) + w_load(0.25) = 0.65 -> keep w_cap + w_load = 0.65 so total = 1

TERMINAL_JOB_STATUSES = {
    JobStatus.SUCCESS.value,
    JobStatus.PARTIAL_SUCCESS.value,
    JobStatus.FAILED.value,
}

CSV_COLUMNS = [
    "batch_id", "suite", "policy", "engine_policy", "config_tag",
    "case_id", "case_level", "case_kind", "repeat_idx",
    "success", "job_success", "job_status",
    "case_score", "pytest_pass_rate", "acceptance_pass_rate", "static_rule_score",
    "first_pass_rate", "avg_retry", "retry_total", "executed_nodes", "total_nodes", "success_nodes",
    "makespan_sec",
    "uncached_prompt_tokens", "cached_tokens", "completion_tokens", "prompt_tokens", "total_tokens",
    "cost_yuan", "llm_calls",
    "jain_coder", "jain_coder_count", "jain_dispatch_all", "coder1_busy_sec", "coder2_busy_sec",
    "task_id", "run_timeout", "run_error", "exam_error", "exam_workdir",
    "per_agent_dispatches", "intervals_json",
]


# =============================================================================
# Pure helpers (unit-testable without DB / Redis / LLM)
# =============================================================================


@dataclass
class RunSpec:
    suite: str
    policy: str
    engine_policy: str
    case_id: str
    repeat_idx: int
    config_tag: str = "default"
    weights_override: dict[str, float] | None = None
    theta_cap_override: float | None = None
    l2_enabled: bool = True
    cache_enabled: bool = False
    auto_hitl: bool = False

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.policy, self.config_tag, self.case_id, self.repeat_idx)

    def db_batch_id(self, batch_id: str) -> str:
        if self.config_tag == "default":
            return batch_id[:64]
        tag = re.sub(r"[^A-Za-z0-9_.-]", "_", self.config_tag)
        digest = hashlib.md5(self.config_tag.encode("utf-8")).hexdigest()[:6]
        return f"{batch_id[:40]}_{tag[:18]}_{digest}"[:64]


def parse_csv_arg(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    vals = [x.strip() for x in raw.split(",") if x.strip()]
    return vals or None


def weights_for_w_load(w_load: float) -> dict[str, float]:
    w_cap = round(DEFAULT_W_CAP_SUM - float(w_load), 4)
    # Keep w_rep=0.25 and w_sem=0.10 untouched -> sum = w_cap + w_load + 0.35 = 1.0
    return {"w_cap": w_cap, "w_load": round(float(w_load), 4), "w_rep": 0.25, "w_sem": 0.10}


def build_run_specs(
    suite: str,
    *,
    policies: list[str] | None = None,
    case_ids: list[str] | None = None,
    repeat: int | None = None,
) -> list[RunSpec]:
    """Build canonical RunSpec list for a non-special suite."""
    specs: list[RunSpec] = []
    if suite == "pilot":
        cids = case_ids or list(PILOT_CASES)
        pols = policies or ["B1", "B2", "B3", "Ours"]
        rep = repeat or 1
        for r in range(rep):
            for cid in cids:
                for p in pols:
                    specs.append(RunSpec("pilot", p, p, cid, r))
        return specs

    if suite == "main":
        cids = case_ids or list(ALL_CASE_IDS)
        pols = policies or ["B1", "B2", "B3", "Ours"]
        rep = repeat or 3
        for r in range(rep):
            for cid in cids:
                for p in pols:
                    specs.append(RunSpec("main", p, p, cid, r))
        return specs

    if suite == "ablation":
        cids = case_ids or list(ABLATION_CASES)
        pols = policies or ["A1", "A2", "A3", "A4"]
        rep = repeat or 3
        for r in range(rep):
            for cid in cids:
                for p in pols:
                    ab = ABLATION_SPECS.get(p)
                    if ab is None:
                        raise ValueError(f"未知消融变体 {p}（可选 A1..A4）")
                    specs.append(
                        RunSpec(
                            "ablation", p, "Ours", cid, r,
                            weights_override=dict(ab["weights"]) if ab["weights"] else None,
                            l2_enabled=bool(ab["l2_enabled"]),
                        )
                    )
        return specs

    if suite in ("sensitivity", "sens_theta", "sens_wload"):
        cids = case_ids or list(SENSITIVITY_CASES)
        rep = repeat or 1
        for r in range(rep):
            if suite in ("sensitivity", "sens_theta"):
                for th in THETA_VALUES:
                    for cid in cids:
                        tag = f"theta={th:g}"
                        specs.append(
                            RunSpec("sens_theta", "Ours", "Ours", cid, r, config_tag=tag, theta_cap_override=th)
                        )
            if suite in ("sensitivity", "sens_wload"):
                for wl in W_LOAD_VALUES:
                    for cid in cids:
                        tag = f"w_load={wl:g}"
                        specs.append(
                            RunSpec(
                                "sens_wload", "Ours", "Ours", cid, r, config_tag=tag,
                                weights_override=weights_for_w_load(wl),
                            )
                        )
        return specs

    if suite == "all":
        return build_ordered_suite_specs(suite, policies=policies, case_ids=case_ids, repeat=repeat)

    raise ValueError(f"build_run_specs 不支持套件 {suite}")


def build_ordered_suite_specs(
    suite: str,
    *,
    policies: list[str] | None = None,
    case_ids: list[str] | None = None,
    repeat: int | None = None,
) -> list[RunSpec]:
    """Ordered specs before interleaving; `all` never inherits main repeat into sensitivity."""
    if suite != "all":
        return build_run_specs(suite, policies=policies, case_ids=case_ids, repeat=repeat)
    specs = build_run_specs("main", policies=policies, case_ids=case_ids, repeat=repeat)
    specs.extend(build_run_specs("ablation", repeat=repeat))
    specs.extend(build_run_specs("sensitivity", repeat=None))  # sensitivity default repeat = 1
    return specs


def interleave_specs(specs: list[RunSpec], shuffle_seed: int = 20261224) -> list[RunSpec]:
    """Interleave (case -> policy) within each (suite, config_tag, repeat_idx) group.

    Each group has its own deterministic shuffle seed derived from the group's cases
    so per-repeat case order is randomized but reproducible. Policies for the same case
    run adjacent to one another (time/model drift spread evenly across B1..Ours).
    """
    groups: dict[tuple[str, str, int], list[RunSpec]] = {}
    group_order: list[tuple[str, str, int]] = []
    for s in specs:
        gk = (s.suite, s.config_tag, s.repeat_idx)
        if gk not in groups:
            groups[gk] = []
            group_order.append(gk)
        groups[gk].append(s)

    out: list[RunSpec] = []
    for gk in group_order:
        grp = groups[gk]
        cids = list(dict.fromkeys(s.case_id for s in grp))
        seed_material = f"{shuffle_seed}|{gk[0]}|{gk[1]}|{gk[2]}"
        seed_int = int(hashlib.md5(seed_material.encode("utf-8")).hexdigest()[:8], 16)
        random.Random(seed_int).shuffle(cids)
        by_case: dict[str, list[RunSpec]] = {cid: [] for cid in cids}
        for s in grp:
            by_case[s.case_id].append(s)
        for cid in cids:
            out.extend(by_case[cid])
    return out


def load_completed_rows(csv_path: Path, journal_path: Path) -> dict[tuple[str, str, str, int], dict[str, Any]]:
    """Load finished runs keyed by (policy, config_tag, case_id, repeat_idx).

    Journal (append-only) overrides CSV so a crash between CSV rewrite and journal write
    never loses a finished run.
    """
    rows: dict[tuple[str, str, str, int], dict[str, Any]] = {}

    def key_of(r: dict[str, Any]) -> tuple[str, str, str, int]:
        return (str(r["policy"]), str(r.get("config_tag") or "default"), str(r["case_id"]), int(r["repeat_idx"]))

    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if not r.get("policy") or not r.get("case_id"):
                    continue
                try:
                    rows[key_of(r)] = r
                except (KeyError, ValueError):
                    continue
    if journal_path.exists():
        with journal_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                    rows[key_of(r)] = r
                except (json.JSONDecodeError, KeyError, ValueError):
                    continue
    return rows


def filter_pending_specs(
    specs: list[RunSpec], completed: dict[tuple[str, str, str, int], dict[str, Any]], *, resume: bool = True
) -> list[RunSpec]:
    if not resume:
        return list(specs)
    return [s for s in specs if s.key not in completed]


def classify_balance_probe(status_code: int, body: str) -> str | None:
    """Classify fatal upstream gateway failures before they produce fake 0-score rows."""
    low = (body or "").lower()
    if status_code == 402 or ("402" in low and "insufficient" in low) or "balance is insufficient" in low:
        return "api_balance_402"
    if status_code == 401 and ("invalid" in low or "authentication" in low):
        return "api_auth_401"
    return None


async def probe_api_balance(settings: AppSettings) -> str | None:
    """Tiny free probe against the ACTIVE chat gateway; aborts before 402/401 poisons CSV."""
    if settings.has_tokenlab_key and settings.model_main in TOKENLAB_CHAT_MODELS:
        url = settings.tokenlab_base_url.rstrip("/") + "/models"
        key = settings.tokenlab_api_key
        method = "get"
        payload = None
    elif settings.has_siliconflow_key:
        url = settings.siliconflow_base_url.rstrip("/") + "/embeddings"
        key = settings.siliconflow_api_key
        method = "post"
        payload = {"model": "BAAI/bge-m3", "input": "ping"}
    else:
        return None
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = (
                await client.get(url, headers={"Authorization": f"Bearer {key}"})
                if method == "get"
                else await client.post(
                    url,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json=payload,
                )
            )
        return classify_balance_probe(r.status_code, r.text)
    except Exception as exc:
        logger.debug("Balance probe network error (ignored, will retry): %s", exc)
        return None


def breaker_reason(
    session_cost: float,
    session_tokens: int,
    *,
    max_cost_yuan: float | None,
    max_tokens: int | None,
) -> str | None:
    if max_cost_yuan is not None and max_cost_yuan > 0 and session_cost >= max_cost_yuan:
        return f"cost breaker tripped: session cost {session_cost:.4f} >= {max_cost_yuan:.4f} CNY"
    if max_tokens is not None and max_tokens > 0 and session_tokens >= max_tokens:
        return f"token breaker tripped: session tokens {session_tokens} >= {max_tokens}"
    return None


def row_for_csv(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k, "") for k in CSV_COLUMNS}
    for k in ("per_agent_dispatches", "intervals_json"):
        v = out.get(k)
        if isinstance(v, (dict, list)):
            out[k] = json.dumps(v, ensure_ascii=False)
    return out


def write_csv_overwrite(csv_path: Path, rows_by_key: dict[Any, dict[str, Any]]) -> None:
    """Rewrite CSV using plain open('w') — never unlink or os.replace."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows_by_key.values():
            w.writerow(row_for_csv(r))
        f.flush()


def append_journal(journal_path: Path, row: dict[str, Any]) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    with journal_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row_for_csv(row), ensure_ascii=False) + "\n")
        f.flush()


# =============================================================================
# Engine context & execution
# =============================================================================


class EngineContext:
    def __init__(self, settings: AppSettings | None = None, *, reset_reputation: bool = True) -> None:
        self.settings = settings or get_settings()
        self.reset_reputation = reset_reputation
        self.engine_db = None
        self.sf = None
        self.redis = None
        self.llm = None
        self.emb = None
        self.engine: SchedulerEngine | None = None
        self.exam_runner = SealedExamRunner()

    async def __aenter__(self) -> "EngineContext":
        self.engine_db = create_engine(self.settings.database_url)
        self.sf = create_session_factory(self.engine_db)
        self.redis = create_redis_client(self.settings.redis_url)
        self.llm = LLMClient(self.settings, session_factory=self.sf)
        self.emb = EmbeddingClient(self.settings, redis_client=self.redis)
        self.engine = SchedulerEngine(
            settings=self.settings,
            session_factory=self.sf,
            redis_client=self.redis,
            llm_client=self.llm,
            embedding_client=self.emb,
            sandbox=SandboxRunner(self.settings),
        )
        await self.engine.start()
        for aid, _spec in default_agent_specs():
            await self.engine.slot_manager.clear(aid)

        if self.reset_reputation:
            async with self.sf() as db:
                rows = (await db.execute(select(AgentReputationRow))).scalars().all()
                existing = {r.agent_id: r for r in rows}
                for aid, spec in default_agent_specs():
                    if aid in existing:
                        r = existing[aid]
                        r.reputation = 0.8
                        r.ewma_score = 0.8
                        r.success_cnt = 0
                        r.fail_cnt = 0
                    else:
                        db.add(AgentReputationRow(agent_id=aid, role=spec.role, reputation=0.8, ewma_score=0.8))
                await db.commit()
            await self.engine.rep_tracker.load_from_db()
            self.engine._pool_template = build_agent_pool(self.engine.rep_tracker)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            if self.engine is not None:
                await self.engine.stop()
        finally:
            try:
                if self.redis is not None:
                    await self.redis.aclose()
            finally:
                if self.engine_db is not None:
                    await self.engine_db.dispose()


async def create_benchmark_job(
    ctx: EngineContext,
    *,
    requirement: str,
    policy: str,
    cfg: dict[str, Any],
) -> str:
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    async with ctx.sf() as db:
        await create_job(
            db, job_id=job_id, requirement=requirement, policy=policy, status="PENDING", config_snapshot=cfg
        )
    return job_id


async def wait_job_terminal(
    ctx: EngineContext,
    job_id: str,
    *,
    timeout_sec: float,
    extra_ok_status: tuple[str, ...] = (),
) -> tuple[Any | None, bool]:
    """Wait until Job reaches terminal status; returns (job_row, timed_out)."""
    deadline = asyncio.get_event_loop().time() + timeout_sec
    valid_statuses = TERMINAL_JOB_STATUSES | set(extra_ok_status)
    while asyncio.get_event_loop().time() < deadline:
        async with ctx.sf() as db:
            job = await db.get(Job, job_id)
        if job is not None and job.status in valid_statuses:
            if job.finished_at is not None or job.status in extra_ok_status:
                await asyncio.sleep(0.4)
                async with ctx.sf() as db:
                    job2 = await db.get(Job, job_id)
                return job2 or job, False
        rt = ctx.engine.runtimes.get(job_id) if ctx.engine is not None else None
        if rt is not None and rt.task is not None and rt.task.done() and job is not None and job.status not in valid_statuses:
            await asyncio.sleep(0.5)
            async with ctx.sf() as db:
                job = await db.get(Job, job_id)
            if job is not None and job.status not in valid_statuses:
                return job, True
        await asyncio.sleep(1.0)
    return None, True


async def force_timeout_job(ctx: EngineContext, job_id: str) -> None:
    rt = ctx.engine.runtimes.get(job_id) if ctx.engine is not None else None
    if rt is not None:
        for t in list(rt.running_tasks.values()):
            t.cancel()
        if rt.task is not None and not rt.task.done():
            rt.task.cancel()
    async with ctx.sf() as db:
        job = await db.get(Job, job_id)
        if job is not None:
            job.status = JobStatus.FAILED.value
            job.finished_at = datetime.now().replace(microsecond=0)
        rows = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == job_id))).scalars().all()
        for r in rows:
            if r.status == NodeStatus.RUNNING.value:
                r.status = NodeStatus.FAILED.value
        await db.commit()


async def upsert_benchmark_run_row(ctx: EngineContext, db_batch_id: str, label: str, case_id: str, repeat_idx: int, m: dict[str, Any]) -> None:
    try:
        async with ctx.sf() as db:
            existing = (
                await db.execute(
                    select(BenchmarkRun).where(
                        BenchmarkRun.batch_id == db_batch_id,
                        BenchmarkRun.policy == label,
                        BenchmarkRun.case_id == case_id,
                        BenchmarkRun.repeat_idx == repeat_idx,
                    )
                )
            ).scalar_one_or_none()
            target = existing or BenchmarkRun(
                batch_id=db_batch_id, policy=label, case_id=case_id, repeat_idx=repeat_idx
            )
            target.success = bool(m["success"])
            target.case_score = float(m["case_score"])
            target.first_pass_rate = float(m["first_pass_rate"])
            target.makespan_sec = float(m["makespan_sec"])
            target.total_tokens = int(m["total_tokens"])
            target.cost_yuan = float(m["cost_yuan"])
            target.jain_index = float(m["jain_coder"])
            target.metrics_json = {k: v for k, v in m.items() if k != "intervals_json"}
            db.add(target)
            await db.commit()
    except Exception as exc:
        logger.warning("MySQL BenchmarkRun upsert failed (CSV still saved): %s", exc)


async def execute_one_spec(
    ctx: EngineContext,
    spec: RunSpec,
    *,
    batch_id: str,
    max_retries: int,
    inner_max_concurrency: int,
    job_timeout_sec: float,
) -> dict[str, Any]:
    case = get_case(spec.case_id)
    frozen = load_frozen_dag_spec_dict(spec.case_id)
    if frozen is None:
        raise RuntimeError(f"缺少用例 {spec.case_id} 的冻结 DAG，请先运行 benchmarks/freeze_dags.py")

    cfg: dict[str, Any] = {
        "auto_hitl": spec.auto_hitl,
        "cache_enabled": spec.cache_enabled,
        "frozen_dag": copy.deepcopy(frozen),
        "weights_override": spec.weights_override,
        "l2_enabled": spec.l2_enabled,
        "max_concurrency": inner_max_concurrency,
        "max_retries_override": max_retries,
        "benchmark_batch_id": spec.db_batch_id(batch_id),
        "case_id": spec.case_id,
        "repeat_idx": spec.repeat_idx,
        "policy_label": spec.policy,
        "config_tag": spec.config_tag,
    }
    if spec.theta_cap_override is not None:
        cfg["theta_cap_override"] = spec.theta_cap_override

    job_id = await create_benchmark_job(
        ctx, requirement=case["requirement"], policy=spec.engine_policy, cfg=cfg
    )
    run_key = f"{batch_id}_{spec.policy}_{spec.config_tag}_{spec.case_id}_r{spec.repeat_idx}"
    assert ctx.engine is not None
    ctx.engine.wake_up(job_id)
    _, timed_out = await wait_job_terminal(ctx, job_id, timeout_sec=job_timeout_sec)
    if timed_out:
        await force_timeout_job(ctx, job_id)
        await asyncio.sleep(1.0)

    metrics = await collect_sealed_metrics(
        session_factory=ctx.sf,
        redis=ctx.redis,
        job_id=job_id,
        case_id=spec.case_id,
        exam_runner=ctx.exam_runner,
        run_key=run_key,
    )
    if timed_out:
        metrics["success"] = False

    out = dict(metrics)
    out.update(
        {
            "batch_id": batch_id,
            "suite": spec.suite,
            "policy": spec.policy,
            "engine_policy": spec.engine_policy,
            "config_tag": spec.config_tag,
            "case_id": spec.case_id,
            "case_level": case["level"],
            "case_kind": case["kind"],
            "repeat_idx": spec.repeat_idx,
            "run_timeout": bool(timed_out),
            "run_error": "job_timeout" if timed_out else "",
            "intervals_json": metrics.get("intervals_json", []),
        }
    )
    out["case_score"] = round(float(out["case_score"]), 6)
    out["cost_yuan"] = round(float(out["cost_yuan"]), 8)
    await upsert_benchmark_run_row(ctx, spec.db_batch_id(batch_id), spec.policy, spec.case_id, spec.repeat_idx, out)
    return out


# =============================================================================
# Special suite 1: HITL full-rerun vs local-resume
# =============================================================================


async def run_hitl_special(ctx: EngineContext, batch_id: str, out_dir: Path) -> None:
    assert ctx.engine is not None and ctx.sf is not None and ctx.redis is not None
    preset = get_preset_dag("hitl_7node")
    preset_dict = preset.model_dump(mode="json")
    all_node_ids = [n["node_id"] for n in preset_dict["nodes"]]

    summary_rows: list[dict[str, Any]] = []
    gantt_rows: list[dict[str, Any]] = []

    async def pre_fault_run(mode: str) -> tuple[str, float, list[dict[str, Any]], float]:
        job_id = await create_benchmark_job(
            ctx,
            requirement=preset.root_goal,
            policy="Ours",
            cfg={
                "preset_dag": copy.deepcopy(preset_dict),
                "auto_hitl": True,
                "cache_enabled": False,
                "max_concurrency": 4,
                "benchmark_batch_id": batch_id,
                "case_id": "HITL7",
                "special_mode": mode,
            },
        )
        await set_fault(ctx.redis, job_id, "B", "always_fail_tests")
        ctx.engine.wake_up(job_id)
        t_start = time.time()

        # Wait for B -> WAITING_HUMAN (and independent branch A,C,E,F to finish for clean comparison)
        deadline = asyncio.get_event_loop().time() + 900
        while asyncio.get_event_loop().time() < deadline:
            async with ctx.sf() as db:
                rows = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == job_id))).scalars().all()
            st = {r.node_id: r.status for r in rows}
            if st.get("B") == NodeStatus.WAITING_HUMAN.value and all(
                st.get(n) == NodeStatus.SUCCESS.value for n in ("A", "C", "E", "F")
            ):
                break
            await asyncio.sleep(1.0)
        else:
            logger.warning("HITL special %s: pre-suspend condition timeout, proceeding", mode)

        await asyncio.sleep(1.5)  # allow final SSE event flush
        raw = await ctx.redis.xrange(f"sse:stream:{job_id}", min="-", max="+")
        pre_intervals = node_intervals_from_events(raw)
        t_suspend = time.time()

        # Pre-suspend intervals with 0-based offsets relative to first interval start
        base_ts = min((i["start_ts"] for i in pre_intervals), default=t_start)
        for it in pre_intervals:
            gantt_rows.append(
                {
                    "job_id": job_id,
                    "mode": mode,
                    "phase": "pre_resume",
                    "node_id": it["node_id"],
                    "agent_id": it["agent_id"],
                    "start_sec": round(it["start_ts"] - base_ts, 3),
                    "end_sec": round(it["end_ts"] - base_ts, 3),
                    "duration_sec": it["duration_sec"],
                }
            )
        return job_id, base_ts, pre_intervals, t_suspend

    async def collect_post_and_finalize(
        job_id: str, base_ts: float, pre_intervals: list[dict[str, Any]], mode: str, t_wall_resume: float
    ) -> dict[str, Any]:
        _job, timed_out = await wait_job_terminal(ctx, job_id, timeout_sec=900)
        if timed_out:
            await force_timeout_job(ctx, job_id)
        await asyncio.sleep(1.5)
        raw = await ctx.redis.xrange(f"sse:stream:{job_id}", min="-", max="+")
        intervals = node_intervals_from_events(raw)
        resume_offset = t_wall_resume - base_ts

        post_ids_set: set[int] = set()
        post_intervals: list[dict[str, Any]] = []
        for it in intervals:
            if it["start_ts"] >= t_wall_resume - 0.8:
                post_intervals.append(it)
                post_ids_set.add(id(it))
        rerun_ids = sorted({it["node_id"] for it in post_intervals})
        pre_end_ts = max((it["end_ts"] for it in pre_intervals), default=t_wall_resume)

        # Rebuild Gantt rows cleanly for this run (replace earlier pre-only rows of same job)
        nonlocal gantt_rows
        gantt_rows = [g for g in gantt_rows if g["job_id"] != job_id]
        for it in intervals:
            phase = "recovery" if id(it) in post_ids_set else "pre_resume"
            gantt_rows.append(
                {
                    "job_id": job_id,
                    "mode": mode,
                    "phase": phase,
                    "node_id": it["node_id"],
                    "agent_id": it["agent_id"],
                    "start_sec": round(it["start_ts"] - base_ts, 3),
                    "end_sec": round(it["end_ts"] - base_ts, 3),
                    "duration_sec": it["duration_sec"],
                }
            )

        recovery_end_rel = (max(it["end_ts"] for it in post_intervals) - base_ts) if post_intervals else resume_offset
        recovery_time_sec = round(max(0.0, (recovery_end_rel - resume_offset)), 3) if post_intervals else 0.0

        async with ctx.sf() as db:
            job_row = await db.get(Job, job_id)
            nodes = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == job_id))).scalars().all()
        total_nodes = len(all_node_ids)
        rerun_count = len(rerun_ids)
        saving_ratio = round(1.0 - rerun_count / total_nodes, 4)
        all_tokens = int(job_row.total_tokens or 0) if job_row else 0
        all_cost = float(job_row.cost_yuan or 0.0) if job_row else 0.0
        return {
            "mode": mode,
            "job_id": job_id,
            "job_status": job_row.status if job_row else "UNKNOWN",
            "job_success": bool(job_row and job_row.status == JobStatus.SUCCESS.value),
            "total_nodes": total_nodes,
            "rerun_node_count": rerun_count,
            "rerun_node_ids": json.dumps(rerun_ids, ensure_ascii=False),
            "reused_node_count": total_nodes - rerun_count,
            "recovery_saving_ratio": saving_ratio,
            "recovery_saving_pct": round(saving_ratio * 100, 2),
            "pre_resume_makespan_sec": round(pre_end_ts - base_ts, 3),
            "resume_offset_sec": round(resume_offset, 3),
            "recovery_time_sec": recovery_time_sec,
            "total_wall_sec": round((job_row.finished_at - job_row.started_at).total_seconds(), 3) if (job_row and job_row.started_at and job_row.finished_at) else 0.0,
            "total_tokens": all_tokens,
            "total_cost_yuan": round(all_cost, 6),
            "succ_nodes": sum(1 for n in nodes if n.status == NodeStatus.SUCCESS.value),
        }

    # Mode 1: Local resume (only B + unexecuted downstream rerun)
    jid1, base1, pre1, _ts1 = await pre_fault_run("local_resume")
    assert ctx.redis is not None and ctx.engine is not None
    await set_fault(ctx.redis, jid1, "B", "off")
    t_resume1 = time.time()
    await resume_node(
        task_id=jid1,
        req=ResumeRequest(node_id="B", force_rerun_downstream=False),
        session_factory=ctx.sf,
        redis=ctx.redis,
        event_bus=ctx.engine.event_bus,
        engine=ctx.engine,
    )
    row1 = await collect_post_and_finalize(jid1, base1, pre1, "Local Resume (Ours)", t_resume1)
    summary_rows.append(row1)
    logger.info("HITL local_resume done: rerun=%s saving=%.1f%% recovery=%.1fs", row1["rerun_node_ids"], row1["recovery_saving_pct"], row1["recovery_time_sec"])

    # Mode 2: Full graph re-run from scratch after suspend (all 7 nodes reset to PENDING)
    jid2, base2, pre2, _ts2 = await pre_fault_run("full_rerun")
    async with ctx.sf() as db:
        rows2 = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == jid2))).scalars().all()
        nodes_map2 = {r.node_id: r for r in rows2}
        updated_nodes = {}
        for did in all_node_ids:
            row = nodes_map2[did]
            node = row_to_node(row)
            node.status = NodeStatus.READY
            node.retry_count = 0
            node.blocked_by_hitl = False
            node.hitl_reason = None
            node.assigned_agent_id = None
            node.critic_score = None
            node.context_version += 1
            node.row_version += 1
            await upsert_node_state(db, jid2, node, commit=False)
            updated_nodes[did] = node
        job2_row = await db.get(Job, jid2)
        if job2_row is not None:
            job2_row.status = "RUNNING"
            job2_row.finished_at = None
        await db.commit()
    await set_fault(ctx.redis, jid2, "B", "off")
    # Clean runtime caches so full rerun starts from fresh context
    rt2 = ctx.engine.runtimes.get(jid2)
    if rt2 is not None:
        for nid in all_node_ids:
            rt2.feedback.pop(nid, None)
            rt2.model_overrides.pop(nid, None)
            rt2.thinking_overrides.pop(nid, None)
            rt2.aux_overrides.pop(nid, None)
            rt2.exclude_once.pop(nid, None)
            rt2.cancel_requests.pop(nid, None)
    t_resume2 = time.time()
    ctx.engine.apply_external_node_updates(jid2, updated_nodes, reset_force_rerun=True, desc_ids=all_node_ids)
    ctx.engine.wake_up(jid2)
    row2 = await collect_post_and_finalize(jid2, base2, pre2, "Full Rerun (Baseline)", t_resume2)
    summary_rows.append(row2)
    logger.info("HITL full_rerun done: rerun=%s saving=%.1f%% recovery=%.1fs", row2["rerun_node_ids"], row2["recovery_saving_pct"], row2["recovery_time_sec"])

    # Write CSVs (overwrite, never unlink)
    sum_csv = out_dir / f"{batch_id}_hitl_summary.csv"
    with sum_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)

    gantt_csv = out_dir / f"{batch_id}_hitl_gantt.csv"
    # Add resume_offset_sec to each row via mode lookup
    resume_by_mode = {r["mode"]: r["resume_offset_sec"] for r in summary_rows}
    with gantt_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["job_id", "mode", "phase", "node_id", "agent_id", "start_sec", "end_sec", "duration_sec", "resume_offset_sec"])
        w.writeheader()
        for g in sorted(gantt_rows, key=lambda x: (x["mode"], x["node_id"], x["start_sec"])):
            w.writerow({**g, "resume_offset_sec": resume_by_mode[g["mode"]]})


# =============================================================================
# Special suite 2: Cache enabled on/off engineering study
# =============================================================================


async def run_cache_special(ctx: EngineContext, batch_id: str, out_dir: Path, case_ids: list[str], max_retries: int, inner_conc: int, timeout_sec: float) -> None:
    assert ctx.redis is not None
    # Clear only Redis LLM result cache keys (not host files) for a clean cold-cache start
    cursor = 0
    while True:
        cursor, keys = await ctx.redis.scan(cursor=cursor, match="llm:cache:*", count=200)
        if keys:
            await ctx.redis.delete(*keys)
        if cursor == 0:
            break

    cases = case_ids[:2] if len(case_ids) >= 2 else ["S02", "M01"]
    rows: list[dict[str, Any]] = []
    for cache_flag in (False, True):
        for rep in range(2):
            for cid in cases:
                spec = RunSpec(
                    "special_cache", "Ours", "Ours", cid, rep,
                    config_tag=f"cache={int(cache_flag)}", cache_enabled=cache_flag,
                )
                r = await execute_one_spec(
                    ctx, spec, batch_id=batch_id, max_retries=max_retries,
                    inner_max_concurrency=inner_conc, job_timeout_sec=timeout_sec,
                )
                r["cache_enabled"] = cache_flag
                r["cache_round"] = rep
                r["cache_phase"] = ("cold" if rep == 0 else "warm") if cache_flag else "off"
                rows.append(r)
                logger.info(
                    "Cache special cache=%s round=%d case=%s score=%.2f tokens=%d cached=%d cost=%.4f makespan=%.1f",
                    cache_flag, rep, cid, r["case_score"], r["total_tokens"], r["cached_tokens"], r["cost_yuan"], r["makespan_sec"],
                )

    path = out_dir / f"{batch_id}_cache.csv"
    cols = list(rows[0].keys()) + ["cache_enabled", "cache_round", "cache_phase"]
    # dedupe column names preserving order
    seen = set()
    ordered_cols = [c for c in cols if not (c in seen or seen.add(c))]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ordered_cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            rr = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in r.items()}
            w.writerow(rr)


# =============================================================================
# Orchestrator with resume, budget/token breaker and Ctrl+C graceful stop
# =============================================================================


async def run_worker_farm(args: argparse.Namespace, out_dir: Path, settings: Any) -> None:
    """Run isolated worker processes, each with its own Redis slot namespace.

    Every worker still runs a full exclusive 6-agent instance pool (top-level
    concurrency=1), so makespan / busy ratio / Jain fairness stay comparable to
    a standalone run while wall-clock throughput scales with --workers.
    Shard CSVs use a leading underscore so plot_results.py never double-counts.
    """
    batch_id = args.batch_id or f"step5_{args.suite}"
    csv_path = out_dir / f"{batch_id}.csv"
    journal_path = out_dir / f"{batch_id}.journal.jsonl"
    suites = ["main", "ablation", "sensitivity"] if args.suite == "all" else [
        s for s in [args.suite] if s != "special"
    ]
    raw: list[RunSpec] = []
    for s in suites:
        raw.extend(
            build_ordered_suite_specs(
                s,
                policies=parse_csv_arg(args.policies) if s in ("main", "pilot") else None,
                case_ids=parse_csv_arg(args.cases) if args.cases else None,
                repeat=args.repeat,
            )
        )
    ordered = interleave_specs(raw, shuffle_seed=args.shuffle_seed)
    completed = {} if args.no_resume else load_completed_rows(csv_path, journal_path)
    # Also recover shard journals left behind by an abrupt parent-process exit so
    # resume never needs a manual merge step.
    if not args.no_resume:
        for i in range(max(1, int(args.workers))):
            sj = out_dir / f"_{batch_id}_w{i}.journal.jsonl"
            sc = out_dir / f"_{batch_id}_w{i}.csv"
            if sj.exists():
                for line in sj.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        key = (row.get("policy"), row.get("config_tag"), row.get("case_id"), int(row.get("repeat_idx", 0)))
                        completed[key] = row
                    except Exception:
                        pass
            elif sc.exists():
                for row in csv.DictReader(sc.open(encoding="utf-8-sig")):
                    key = (row.get("policy"), row.get("config_tag"), row.get("case_id"), int(row.get("repeat_idx", 0)))
                    completed[key] = row
    todo = filter_pending_specs(ordered, completed, resume=not args.no_resume)
    n = max(1, int(args.workers))
    print(
        f"[run_all] worker_farm: workers={n} planned={len(ordered)} already_done={len(ordered) - len(todo)} to_run={len(todo)}",
        flush=True,
    )
    if not todo:
        return

    # Round-robin shard assignment keeps every policy/case balanced across workers
    shards: list[list[RunSpec]] = [[] for _ in range(n)]
    for idx, spec in enumerate(todo):
        shards[idx % n].append(spec)

    procs: list[asyncio.subprocess.Process] = []
    for i, shard in enumerate(shards):
        if not shard:
            continue
        spec_file = out_dir / f"_{batch_id}_w{i}_specs.json"
        spec_file.write_text(
            json.dumps([s.__dict__ for s in shard], ensure_ascii=False), encoding="utf-8"
        )
        cmd = [
            sys.executable, str(Path(__file__).resolve()),
            "--suite", args.suite, "--batch-id", batch_id,
            "--spec-file", str(spec_file),
            "--concurrency", "1",
            "--inner-max-concurrency", str(args.inner_max_concurrency),
            "--job-timeout-sec", str(args.job_timeout_sec),
            "--shuffle-seed", str(args.shuffle_seed),
            "--shard-index", str(i), "--shard-count", str(n),
            "--skip-special",
        ]
        if args.policies:
            cmd += ["--policies", args.policies]
        if args.cases:
            cmd += ["--cases", args.cases]
        if args.repeat is not None:
            cmd += ["--repeat", str(args.repeat)]
        if args.max_retries is not None:
            cmd += ["--max-retries", str(args.max_retries)]
        if args.max_cost_yuan is not None:
            cmd += ["--max-cost-yuan", str(args.max_cost_yuan)]
        if args.daily_max_tokens:
            cmd += ["--daily-max-tokens", str(max(1, args.daily_max_tokens // n))]
        if args.no_resume:
            cmd.append("--no-resume")
        if not args.reset_reputation:
            cmd.append("--no-reset-reputation")
        env = os.environ.copy()
        env["MASCHEDULER_SLOT_NS"] = f"w{i}"
        procs.append(await asyncio.create_subprocess_exec(*cmd, env=env))
        print(f"[run_all] worker {i} started pid={procs[-1].pid} assigned={len(shard)} specs", flush=True)

    codes = await asyncio.gather(*(p.wait() for p in procs))
    print(f"[run_all] worker_farm exit codes={list(codes)}", flush=True)

    merged = {} if args.no_resume else load_completed_rows(csv_path, journal_path)
    for i in range(n):
        sj = out_dir / f"_{batch_id}_w{i}.journal.jsonl"
        sc = out_dir / f"_{batch_id}_w{i}.csv"
        if sj.exists():
            for line in sj.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        row = json.loads(line)
                        key = (row.get("policy"), row.get("config_tag"), row.get("case_id"), int(row.get("repeat_idx", 0)))
                        merged[key] = row
                    except Exception:
                        pass
        elif sc.exists():
            for row in csv.DictReader(sc.open(encoding="utf-8-sig")):
                key = (row.get("policy"), row.get("config_tag"), row.get("case_id"), int(row.get("repeat_idx", 0)))
                merged[key] = row
    if merged:
        write_csv_overwrite(csv_path, merged)
        with journal_path.open("w", encoding="utf-8") as f:
            for row in merged.values():
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"[run_all] worker_farm merged {len(merged)} rows -> {csv_path}", flush=True)


async def run_unattended(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    out_dir = RESULTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    batch_id = args.batch_id or f"step5_{args.suite}"

    settings = get_settings()
    if args.workers > 1 and args.shard_count <= 1:
        await run_worker_farm(args, out_dir, settings)
        args.workers = 1
    max_cost = args.max_cost_yuan if args.max_cost_yuan is not None else float(settings.max_batch_cost_yuan)
    max_tokens = args.daily_max_tokens

    stop_event = asyncio.Event()
    sigint_count = {"n": 0}
    loop = asyncio.get_running_loop()

    def on_sigint(*_a: Any) -> None:
        sigint_count["n"] += 1
        if sigint_count["n"] == 1:
            loop.call_soon_threadsafe(stop_event.set)
            print("\n[run_all] Ctrl+C received: stop scheduling NEW runs, finishing in-flight run(s)... Press Ctrl+C again to cancel immediately.", flush=True)
        else:
            loop.call_soon_threadsafe(stop_event.set)
            print("\n[run_all] Second Ctrl+C: cancelling immediately.", flush=True)
            for t in asyncio.all_tasks(loop):
                t.cancel()

    prev_handler = None
    try:
        prev_handler = signal.signal(signal.SIGINT, on_sigint)
    except ValueError:
        # Not in main thread (e.g. unit test) -> skip signal registration
        prev_handler = None

    if args.shard_count and args.shard_count > 1:
        csv_path = out_dir / f"_{batch_id}_w{args.shard_index}.csv"
        journal_path = out_dir / f"_{batch_id}_w{args.shard_index}.journal.jsonl"
    else:
        csv_path = out_dir / f"{batch_id}.csv"
        journal_path = out_dir / f"{batch_id}.journal.jsonl"

    try:
        # Run special suites separately when requested explicitly (or at end of --suite all).
        # Pilot is a pre-experiment and must NOT be re-run as part of --suite all.
        suites_to_run = ["main", "ablation", "sensitivity"] if args.suite == "all" else [args.suite]
        non_special = [s for s in suites_to_run if s != "special"]
        run_special = args.suite == "special" or (args.suite == "all" and not args.skip_special)

        async with EngineContext(settings, reset_reputation=args.reset_reputation) as ctx:
            if non_special:
                if args.spec_file:
                    ordered = [
                        RunSpec(**s) for s in json.loads(Path(args.spec_file).read_text(encoding="utf-8"))
                    ]
                    completed = {}
                    todo = ordered
                    # Fresh shard journals per launch: resume is handled by parent via spec files.
                    journal_path.write_text("", encoding="utf-8")
                    total_planned = len(ordered)
                    done_before = 0
                else:
                    raw_specs: list[RunSpec] = []
                    for s in non_special:
                        raw_specs.extend(
                            build_ordered_suite_specs(
                                s,
                                policies=parse_csv_arg(args.policies) if s in ("main", "pilot") else None,
                                case_ids=parse_csv_arg(args.cases) if args.cases else None,
                                repeat=args.repeat,
                            )
                        )
                    ordered = interleave_specs(raw_specs, shuffle_seed=args.shuffle_seed)
                    completed = load_completed_rows(csv_path, journal_path)
                    if args.no_resume:
                        completed = {}
                    todo = filter_pending_specs(ordered, completed, resume=not args.no_resume)
                    if args.shard_count and args.shard_count > 1:
                        todo = [s for idx, s in enumerate(todo) if idx % args.shard_count == args.shard_index]
                    total_planned = len(ordered)
                    done_before = total_planned - len(todo)

                total_planned = len(ordered)
                done_before = total_planned - len(todo)
                session_cost = 0.0
                session_tokens = 0
                breaker_msg: str | None = None

                print(
                    f"[run_all] batch_id={batch_id} planned={total_planned} already_done={done_before} to_run={len(todo)} "
                    f"max_cost_yuan={max_cost} max_tokens={max_tokens} concurrency={args.concurrency}",
                    flush=True,
                )

                sem = asyncio.Semaphore(max(1, args.concurrency))
                session_lock = asyncio.Lock()
                max_retries = args.max_retries if args.max_retries is not None else int(settings.max_retries)
                inner_conc = args.inner_max_concurrency
                timeout_sec = args.job_timeout_sec
                balance_holder: list[str] = []

                async def worker(spec: RunSpec, idx: int) -> None:
                    nonlocal session_cost, session_tokens
                    async with sem:
                        if stop_event.is_set():
                            return
                        probe_err = await probe_api_balance(settings)
                        if probe_err:
                            balance_holder.append(
                                f"Active chat gateway rejected the key ({probe_err}) — batch paused before "
                                "recording fake 0-score rows. Check/renew the API key and re-run the same command to resume."
                            )
                            stop_event.set()
                            return
                        t0 = time.perf_counter()
                        try:
                            row = await execute_one_spec(
                                ctx, spec, batch_id=batch_id, max_retries=max_retries,
                                inner_max_concurrency=inner_conc, job_timeout_sec=timeout_sec,
                            )
                        except (Exception, SystemExit) as exc:
                            logger.exception("Run crashed %s %s %s", spec.policy, spec.case_id, spec.key)
                            row = {
                                "batch_id": batch_id, "suite": spec.suite, "policy": spec.policy,
                                "engine_policy": spec.engine_policy, "config_tag": spec.config_tag,
                                "case_id": spec.case_id, "case_level": get_case(spec.case_id)["level"],
                                "case_kind": get_case(spec.case_id)["kind"], "repeat_idx": spec.repeat_idx,
                                "success": False, "job_success": False, "job_status": "RUNNER_ERROR",
                                "case_score": 0.0, "pytest_pass_rate": 0.0, "acceptance_pass_rate": 0.0,
                                "static_rule_score": 0.0, "first_pass_rate": 0.0, "avg_retry": 0.0,
                                "retry_total": 0, "executed_nodes": 0, "total_nodes": 0, "success_nodes": 0,
                                "makespan_sec": 0.0, "uncached_prompt_tokens": 0, "cached_tokens": 0,
                                "completion_tokens": 0, "prompt_tokens": 0, "total_tokens": 0, "cost_yuan": 0.0,
                                "llm_calls": 0, "jain_coder": 1.0, "jain_coder_count": 1.0, "jain_dispatch_all": 1.0,
                                "coder1_busy_sec": 0.0, "coder2_busy_sec": 0.0, "task_id": "",
                                "run_timeout": False, "run_error": f"{type(exc).__name__}: {str(exc)[:300]}",
                                "exam_error": "", "exam_workdir": "", "per_agent_dispatches": {}, "intervals_json": [],
                            }
                        async with session_lock:
                            completed[spec.key] = row
                            write_csv_overwrite(csv_path, completed)
                            append_journal(journal_path, row)
                            session_cost += float(row.get("cost_yuan") or 0.0)
                            session_tokens += int(row.get("total_tokens") or 0)
                            n_done = sum(1 for k in completed if k in {s.key for s in ordered})
                            elapsed = time.perf_counter() - t0
                            print(
                                f"[{n_done}/{total_planned}] {spec.suite} {spec.policy} {spec.config_tag} "
                                f"{spec.case_id} r={spec.repeat_idx} score={row.get('case_score', 0):.3f} "
                                f"ok={row.get('success')} ms={row.get('makespan_sec', 0):.0f}s ({elapsed:.0f}s) "
                                f"tok={row.get('total_tokens', 0)} cost=¥{row.get('cost_yuan', 0):.4f} "
                                f"session_cost=¥{session_cost:.2f} err={row.get('run_error') or '-'}",
                                flush=True,
                            )
                            reason = breaker_reason(session_cost, session_tokens, max_cost_yuan=max_cost, max_tokens=max_tokens)
                            if reason and not breaker_msg_holder:
                                breaker_msg_holder.append(reason)
                                stop_event.set()

                breaker_msg_holder: list[str] = []
                # Launch worker tasks incrementally (bounded pending task queue) so breaker/stop works promptly
                pending: set[asyncio.Task] = set()
                it = iter(todo)
                for spec in todo:
                    if stop_event.is_set():
                        break
                    # Keep at most 4x concurrency queued so Ctrl+C / breaker stops dispatch quickly
                    if args.concurrency == 1:
                        await worker(spec, 0)
                        if stop_event.is_set():
                            break
                    else:
                        t = asyncio.create_task(worker(spec, 0))
                        pending.add(t)
                        if len(pending) >= args.concurrency * 2:
                            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

                breaker_msg = breaker_msg_holder[0] if breaker_msg_holder else None
                if breaker_msg:
                    print(f"[run_all] BREAKER STOP: {breaker_msg}", flush=True)
                if balance_holder:
                    print(f"[run_all] BALANCE STOP: {balance_holder[0]}", flush=True)
                    return 2
                remaining = filter_pending_specs(ordered, completed, resume=True)
                if remaining:
                    print(
                        f"[run_all] Unfinished runs remaining: {len(remaining)}. Resume with the same command "
                        f"(or pass --batch-id {batch_id}).",
                        flush=True,
                    )
                else:
                    print(f"[run_all] All non-special runs finished! CSV -> {csv_path}", flush=True)

            if run_special and not stop_event.is_set() and not (args.shard_count and args.shard_count > 1):
                print("[run_all] Starting special suite (HITL resume comparison + cache on/off)...", flush=True)
                try:
                    await run_hitl_special(ctx, batch_id, out_dir)
                except (Exception, SystemExit) as exc:
                    logger.exception("HITL special failed: %s", exc)
                if not stop_event.is_set():
                    try:
                        cache_cases = parse_csv_arg(args.cases) or ["S02", "M01"]
                        await run_cache_special(
                            ctx, batch_id, out_dir, cache_cases,
                            args.max_retries if args.max_retries is not None else int(settings.max_retries),
                            args.inner_max_concurrency, args.job_timeout_sec,
                        )
                    except (Exception, SystemExit) as exc:
                        logger.exception("Cache special failed: %s", exc)

        if args.generate_plots and not stop_event.is_set() and not (args.shard_count and args.shard_count > 1):
            try:
                import plot_results

                plot_results.generate_all(results_dir=out_dir, pattern=f"{batch_id}*.csv")
            except (Exception, SystemExit) as exc:
                logger.warning("Auto plot generation skipped/failed: %s", exc)
        return 0
    finally:
        if prev_handler is not None:
            try:
                signal.signal(signal.SIGINT, prev_handler)
            except Exception:
                pass


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MAS-Scheduler Step 5 benchmark batch runner (resumable, budget-capped)")
    p.add_argument("--suite", default="pilot", choices=["pilot", "main", "ablation", "sensitivity", "special", "all"])
    p.add_argument("--policies", default=None, help="Comma list e.g. B1,B2,B3,Ours")
    p.add_argument("--cases", default=None, help="Comma list e.g. S01,M01,C01 (overrides suite default case list)")
    p.add_argument("--repeat", type=int, default=None, help="Repeat count (defaults: pilot=1, main=3, ablation=3, sensitivity=1)")
    p.add_argument("--concurrency", type=int, default=1, help="Concurrent top-level runs (default 1 = exclusive instance pool for clean makespan/Jain)")
    p.add_argument("--spec-file", default=None, help=argparse.SUPPRESS)
    p.add_argument("--workers", type=int, default=1, help="Isolated worker processes (each owns an exclusive pool via its own Redis slot namespace)")
    p.add_argument("--shard-index", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--shard-count", type=int, default=1, help=argparse.SUPPRESS)
    p.add_argument("--inner-max-concurrency", type=int, default=4, help="Max concurrent DAG nodes inside one job (default 4)")
    p.add_argument("--max-retries", type=int, default=None, help="Per-node business retry limit (default settings.max_retries=3)")
    p.add_argument("--job-timeout-sec", type=float, default=1800.0, help="Per-run timeout in seconds (default 1800)")
    p.add_argument("--max-cost-yuan", type=float, default=None, help="Session cost breaker in CNY (default settings.max_batch_cost_yuan=120)")
    p.add_argument("--daily-max-tokens", type=int, default=0, help="Session Token breaker (0 = disabled)")
    p.add_argument("--shuffle-seed", type=int, default=20261224, help="Base seed for per-repeat case shuffle")
    p.add_argument("--batch-id", default=None, help="Batch ID (default deterministic step5_<suite> for automatic resume)")
    p.add_argument("--no-resume", action="store_true", help="Ignore existing CSV/journal and run from scratch")
    p.add_argument("--no-reset-reputation", action="store_false", dest="reset_reputation", help="Do not reset EWMA reputation to 0.8 at start")
    p.set_defaults(reset_reputation=True)
    p.add_argument("--skip-special", action="store_true", help="When --suite all, skip special HITL/cache suites")
    p.add_argument("--generate-plots", action="store_true", help="Auto-run plot_results after finishing")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    return asyncio.run(run_unattended(args))


if __name__ == "__main__":
    raise SystemExit(main())
