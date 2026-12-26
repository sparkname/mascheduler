"""Batch strategy/ablation runner for the strategy comparison console (§7, §8.4, §9.1).

Key guarantees per thesis plan:
- Frozen DAGs: every policy runs on the identical frozen Planner DAG per case.
- auto_hitl=False and cache_enabled=False by default (无人值守批测铁律).
- Interleaved (policy, case, repeat) execution order so time/model drift is spread evenly.
- Every run is persisted into MySQL `benchmark_runs` and linked to its `task_id` for replay.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from app.benchmark.catalog import get_case
from app.benchmark.frozen import ensure_frozen_dag
from app.core.config import AppSettings
from app.db.crud import create_job
from app.db.models import BenchmarkRun, ExecutionLog, Job, TaskNodeRow
from app.llm.deepseek_client import LLMClient
from app.scheduler.engine import SchedulerEngine
from app.schemas.dag import JobStatus

logger = logging.getLogger(__name__)

TERMINAL_JOB_STATUSES = {
    JobStatus.SUCCESS.value,
    JobStatus.PARTIAL_SUCCESS.value,
    JobStatus.FAILED.value,
}

ALL_AGENT_IDS = [
    "CoderAgent-1",
    "CoderAgent-2",
    "DesignerAgent-1",
    "DocReviewerAgent-1",
    "PlannerAgent-1",
    "TesterAgent-1",
]

ABLATION_SPECS: dict[str, dict[str, Any]] = {
    "A1": {"weights": {"w_load": 0.0}, "l2_enabled": True, "label": "A1 (Ours w/o Load)"},
    "A2": {"weights": {"w_rep": 0.0}, "l2_enabled": True, "label": "A2 (Ours w/o Rep)"},
    "A3": {"weights": {"w_cap": 0.0}, "l2_enabled": True, "label": "A3 (Ours w/o Cap)"},
    "A4": {"weights": None, "l2_enabled": False, "label": "A4 (Ours w/o L2降级)"},
}

VALID_BATCH_POLICIES = ("B1", "B2", "B3", "Ours", "A1", "A2", "A3", "A4")


def jain_fairness(values: list[float]) -> float:
    if not values or all(v == 0 for v in values):
        return 1.0
    s = sum(values)
    sq = sum(v * v for v in values)
    return round((s * s) / (len(values) * sq), 4) if sq > 0 else 1.0


def _mean_std(vals: list[float]) -> tuple[float, float]:
    if not vals:
        return 0.0, 0.0
    m = sum(vals) / len(vals)
    if len(vals) < 2:
        return round(m, 4), 0.0
    var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1)
    return round(m, 4), round(math.sqrt(var), 4)


class BenchmarkBatchManager:
    def __init__(
        self,
        *,
        settings: AppSettings,
        session_factory,
        engine: SchedulerEngine,
        llm: LLMClient,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.engine = engine
        self.llm = llm
        self.batches: dict[str, dict[str, Any]] = {}
        self._freeze_locks: dict[str, asyncio.Lock] = {}

    def list_batches(self) -> list[dict[str, Any]]:
        out = []
        for b in sorted(self.batches.values(), key=lambda x: x["created_at"], reverse=True):
            out.append(
                {
                    "batch_id": b["batch_id"],
                    "status": b["status"],
                    "total_planned": b["total_planned"],
                    "policies": b["params"]["policies"],
                    "case_ids": b["params"]["case_ids"],
                    "repeat": b["params"]["repeat"],
                    "created_at": b["created_at"],
                }
            )
        return out[:20]

    async def start_batch(self, params: dict[str, Any]) -> dict[str, Any]:
        policies = list(dict.fromkeys(params["policies"]))
        case_ids = list(dict.fromkeys(params["case_ids"]))
        for p in policies:
            if p not in VALID_BATCH_POLICIES:
                raise ValueError(f"不支持的策略/消融变体 {p}，可选 {VALID_BATCH_POLICIES}")
        for cid in case_ids:
            get_case(cid)  # raises KeyError on unknown

        if any(b.get("status") == "running" for b in self.batches.values()):
            raise ValueError("已有策略对比批次在运行，请等待当前批次结束后再启动")

        repeat = max(1, min(int(params.get("repeat") or 1), 20))
        concurrency = max(1, min(int(params.get("concurrency") or 2), 8))
        clean = {
            "policies": policies,
            "case_ids": case_ids,
            "repeat": repeat,
            "concurrency": concurrency,
            "cache_enabled": bool(params.get("cache_enabled", False)),
            "auto_hitl": bool(params.get("auto_hitl", False)),
            "max_retries": max(0, int(params.get("max_retries", 1))),
            "inner_max_concurrency": max(1, min(int(params.get("inner_max_concurrency", 4)), 8)),
            "weights_override": params.get("weights_override"),
        }
        batch_id = f"batch_{uuid.uuid4().hex[:8]}"
        total_planned = len(policies) * len(case_ids) * repeat
        state: dict[str, Any] = {
            "batch_id": batch_id,
            "status": "running",
            "total_planned": total_planned,
            "params": clean,
            "created_at": datetime.now().astimezone().isoformat(),
            "task": None,
        }
        self.batches[batch_id] = state
        state["task"] = asyncio.create_task(
            self._run_batch(state), name=f"benchmark-{batch_id}"
        )
        return {"batch_id": batch_id, "status": "running", "total_planned": total_planned}

    async def _get_frozen(self, cid: str) -> dict[str, Any]:
        lock = self._freeze_locks.setdefault(cid, asyncio.Lock())
        async with lock:
            return await ensure_frozen_dag(cid, self.llm, self.settings)

    async def _run_batch(self, state: dict[str, Any]) -> None:
        p = state["params"]
        # Interleaved: repeat -> case -> policy so every policy faces similar load windows
        combos: list[tuple[str, str, int]] = []
        for r in range(p["repeat"]):
            for cid in p["case_ids"]:
                for policy in p["policies"]:
                    combos.append((policy, cid, r))

        sem = asyncio.Semaphore(p["concurrency"])

        async def guarded(combo: tuple[str, str, int]) -> None:
            async with sem:
                try:
                    await self._run_single(state["batch_id"], *combo, p)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Benchmark run failed %s: %s", combo, exc)
                    await self._persist_error_run(state["batch_id"], *combo, str(exc))

        try:
            await asyncio.gather(*(guarded(c) for c in combos))
            state["status"] = "finished"
        except asyncio.CancelledError:
            state["status"] = "cancelled"
            raise
        except Exception as exc:
            logger.exception("Batch %s crashed: %s", state["batch_id"], exc)
            state["status"] = "failed"

    async def _run_single(
        self,
        batch_id: str,
        policy_label: str,
        case_id: str,
        repeat_idx: int,
        params: dict[str, Any],
    ) -> None:
        spec = ABLATION_SPECS.get(policy_label)
        engine_policy = "Ours" if spec is not None else policy_label
        weights = dict(spec["weights"]) if spec and spec["weights"] else {}
        if params.get("weights_override"):
            weights.update(params["weights_override"])
        l2_enabled = spec["l2_enabled"] if spec else True

        frozen_dag = await self._get_frozen(case_id)
        case = get_case(case_id)
        job_id = f"job_{uuid.uuid4().hex[:10]}"

        cfg = {
            "auto_hitl": False,
            "cache_enabled": params["cache_enabled"],
            "frozen_dag": frozen_dag,
            "weights_override": weights or None,
            "l2_enabled": l2_enabled,
            "max_concurrency": params["inner_max_concurrency"],
            "max_retries_override": params["max_retries"],
            "benchmark_batch_id": batch_id,
            "case_id": case_id,
            "repeat_idx": repeat_idx,
            "policy_label": policy_label,
        }
        async with self.session_factory() as db:
            await create_job(
                db,
                job_id=job_id,
                requirement=f"【{case_id} {case['title']}】{case['requirement']}",
                policy=engine_policy,
                status="PENDING",
                config_snapshot=cfg,
            )

        self.engine.wake_up(job_id)

        # Wait until Job reaches a terminal aggregate state (no HITL in auto_hitl=False)
        deadline = asyncio.get_event_loop().time() + 1800.0
        final_job: Job | None = None
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(1.0)
            async with self.session_factory() as db:
                job = await db.get(Job, job_id)
                if job is not None and job.status in TERMINAL_JOB_STATUSES and not job.finished_at is None:
                    final_job = job
                    break
                # Terminal check with grace: status may turn SUCCESS slightly before finished_at commit
                if job is not None and job.status in TERMINAL_JOB_STATUSES:
                    await asyncio.sleep(0.5)
                    job2 = await db.get(Job, job_id)
                    if job2 is not None and job2.status in TERMINAL_JOB_STATUSES:
                        final_job = job2
                        break

        metrics = await self._collect_run_metrics(job_id)
        if final_job is None:
            metrics["timeout_error"] = "批测单运行超过 1800s 未进入终态"

        row = BenchmarkRun(
            batch_id=batch_id,
            policy=policy_label,
            case_id=case_id,
            repeat_idx=repeat_idx,
            success=bool(metrics["success"]),
            case_score=float(metrics["case_score"]),
            first_pass_rate=float(metrics["first_pass_rate"]),
            makespan_sec=float(metrics["makespan_sec"]),
            total_tokens=int(metrics["total_tokens"]),
            cost_yuan=float(metrics["cost_yuan"]),
            jain_index=float(metrics["jain_index"]),
            metrics_json=metrics,
        )
        async with self.session_factory() as db:
            db.add(row)
            await db.commit()
        logger.info(
            "Benchmark run done batch=%s policy=%s case=%s rep=%d success=%s score=%.2f makespan=%.1fs tokens=%d jain=%.3f",
            batch_id, policy_label, case_id, repeat_idx, row.success, row.case_score,
            row.makespan_sec, row.total_tokens, row.jain_index,
        )

    async def _persist_error_run(
        self, batch_id: str, policy: str, case_id: str, repeat_idx: int, err: str
    ) -> None:
        row = BenchmarkRun(
            batch_id=batch_id,
            policy=policy,
            case_id=case_id,
            repeat_idx=repeat_idx,
            success=False,
            case_score=0.0,
            first_pass_rate=0.0,
            makespan_sec=0.0,
            total_tokens=0,
            cost_yuan=0.0,
            jain_index=0.0,
            metrics_json={"error": err[:500], "score_mode": "runtime_node_pass_proxy"},
        )
        try:
            async with self.session_factory() as db:
                db.add(row)
                await db.commit()
        except Exception:
            logger.exception("Failed to persist error benchmark row")

    async def _collect_run_metrics(self, job_id: str) -> dict[str, Any]:
        async with self.session_factory() as db:
            job = await db.get(Job, job_id)
            nodes = (
                (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == job_id)))
                .scalars()
                .all()
            )
            dispatch_rows = (
                (
                    await db.execute(
                        select(ExecutionLog.agent_id).where(
                            ExecutionLog.job_id == job_id,
                            ExecutionLog.action == "DISPATCH_REQ",
                        )
                    )
                )
                .all()
            )

        total_nodes = max(1, len(nodes))
        succ_nodes = sum(1 for n in nodes if n.status == "SUCCESS")
        first_pass = sum(1 for n in nodes if n.status == "SUCCESS" and (n.retry_count or 0) == 0)
        node_pass_rate = succ_nodes / total_nodes
        critics = [
            float((n.definition_json or {}).get("critic_score"))
            for n in nodes
            if (n.definition_json or {}).get("critic_score") is not None
        ]
        mean_critic = sum(critics) / len(critics) if critics else node_pass_rate

        dispatch_counts = Counter(aid for (aid,) in dispatch_rows if aid)
        load_vec = [float(dispatch_counts.get(aid, 0)) for aid in ALL_AGENT_IDS]
        jain = jain_fairness(load_vec)

        is_success = bool(job is not None and job.status == JobStatus.SUCCESS.value)
        # Runtime composite score for Step 4 dashboard (Step 5 replaces with sealed test_case.py CaseScore)
        case_score = round(100.0 * (0.7 * node_pass_rate + 0.3 * mean_critic), 2)

        makespan = 0.0
        if job and job.started_at:
            end = job.finished_at or datetime.now()
            makespan = max(0.0, (end - job.started_at).total_seconds())

        return {
            "task_id": job_id,
            "job_status": job.status if job else "UNKNOWN",
            "success": is_success,
            "case_score": case_score,
            "score_mode": "runtime_node_pass_proxy",
            "node_pass_rate": round(node_pass_rate, 4),
            "mean_critic": round(mean_critic, 4),
            "first_pass_rate": round(first_pass / total_nodes, 4),
            "total_nodes": len(nodes),
            "success_nodes": succ_nodes,
            "retry_total": sum(int(n.retry_count or 0) for n in nodes),
            "per_agent_dispatches": {aid: dispatch_counts.get(aid, 0) for aid in ALL_AGENT_IDS},
            "makespan_sec": round(makespan, 3),
            "total_tokens": int(job.total_tokens or 0) if job else 0,
            "cost_yuan": round(float(job.cost_yuan or 0.0), 6) if job else 0.0,
            "jain_index": jain,
        }

    async def get_batch_report(self, batch_id: str | None = None) -> dict[str, Any]:
        if batch_id is None:
            batches = self.list_batches()
            batch_id = batches[0]["batch_id"] if batches else None
        if batch_id is None:
            return {
                "batch_id": None,
                "status": "empty",
                "total_planned": 0,
                "completed_count": 0,
                "policy_stats": [],
                "runs": [],
                "batches": self.list_batches(),
            }

        async with self.session_factory() as db:
            rows = (
                (
                    await db.execute(
                        select(BenchmarkRun)
                        .where(BenchmarkRun.batch_id == batch_id)
                        .order_by(BenchmarkRun.id.asc())
                    )
                )
                .scalars()
                .all()
            )

        state = self.batches.get(batch_id)
        total_planned = state["total_planned"] if state else len(rows)
        status = state["status"] if state else ("finished" if rows else "unknown")

        run_list = [
            {
                "batch_id": r.batch_id,
                "policy": r.policy,
                "case_id": r.case_id,
                "repeat_idx": r.repeat_idx,
                "success": bool(r.success),
                "case_score": r.case_score,
                "first_pass_rate": r.first_pass_rate,
                "makespan_sec": r.makespan_sec,
                "total_tokens": r.total_tokens,
                "cost_yuan": r.cost_yuan,
                "jain_index": r.jain_index,
                "metrics_json": r.metrics_json or {},
                "task_id": (r.metrics_json or {}).get("task_id"),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]

        by_policy: dict[str, list[dict[str, Any]]] = {}
        for item in run_list:
            by_policy.setdefault(item["policy"], []).append(item)

        policy_stats = []
        for policy, items in by_policy.items():
            sr_vals = [100.0 if x["success"] else 0.0 for x in items]
            ms_vals = [x["makespan_sec"] for x in items]
            tk_vals = [float(x["total_tokens"]) for x in items]
            jn_vals = [x["jain_index"] for x in items]
            cs_vals = [x["case_score"] for x in items]
            sr_m, sr_s = _mean_std(sr_vals)
            ms_m, ms_s = _mean_std(ms_vals)
            tk_m, tk_s = _mean_std(tk_vals)
            jn_m, jn_s = _mean_std(jn_vals)
            cs_m, cs_s = _mean_std(cs_vals)
            policy_stats.append(
                {
                    "policy": policy,
                    "runs": len(items),
                    "success_rate": round(sr_m, 2),
                    "success_rate_std": sr_s,
                    "makespan_mean": ms_m,
                    "makespan_std": ms_s,
                    "tokens_mean": round(tk_m, 1),
                    "tokens_std": round(tk_s, 1),
                    "jain_mean": jn_m,
                    "jain_std": jn_s,
                    "case_score_mean": cs_m,
                    "case_score_std": cs_s,
                    "cost_sum": round(sum(x["cost_yuan"] for x in items), 4),
                }
            )
        order = {p: i for i, p in enumerate(VALID_BATCH_POLICIES)}
        policy_stats.sort(key=lambda x: order.get(x["policy"], 99))

        return {
            "batch_id": batch_id,
            "status": status,
            "total_planned": total_planned,
            "completed_count": len(run_list),
            "policy_stats": policy_stats,
            "runs": run_list,
            "batches": self.list_batches(),
        }
