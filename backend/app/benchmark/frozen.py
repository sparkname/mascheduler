"""Frozen Planner DAG storage & retrieval (§9.1).

Frozen DAG files live at <repo_root>/benchmarks/frozen_dags/{case_id}.json.
Running B1/B2/B3/Ours on a case always loads the SAME frozen DAG so that
Planner decomposition randomness is isolated from agent-allocation comparison.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.benchmark.catalog import get_case
from app.core.config import AppSettings
from app.llm.deepseek_client import LLMClient
from app.scheduler.planner import Planner
from app.scheduler.topology import analyze_dag
from app.schemas.dag import DagSpec

REPO_ROOT = Path(__file__).resolve().parents[3]
FROZEN_DIR = REPO_ROOT / "benchmarks" / "frozen_dags"


def frozen_path(case_id: str) -> Path:
    return FROZEN_DIR / f"{case_id}.json"


def load_frozen_record(case_id: str) -> dict[str, Any] | None:
    p = frozen_path(case_id)
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    # Support both wrapped {"case_id": ..., "dag": {...}} and raw DagSpec JSON
    if "dag" not in data and "nodes" in data:
        data = {"case_id": case_id, "dag": data, "source": "legacy"}
    return data


def load_frozen_dag_spec_dict(case_id: str) -> dict[str, Any] | None:
    rec = load_frozen_record(case_id)
    if rec is None:
        return None
    return rec["dag"]


def save_frozen_dag(case_id: str, dag: DagSpec, *, model: str, attempts: int = 1, source: str = "Planner") -> dict[str, Any]:
    FROZEN_DIR.mkdir(parents=True, exist_ok=True)
    analyze_dag(dag)  # Kahn cycle & dependency validation before freezing
    record = {
        "case_id": case_id,
        "frozen_at": datetime.now().astimezone().isoformat(),
        "model": model,
        "source": source,
        "planner_attempts": attempts,
        "node_count": len(dag.nodes),
        "dag": dag.model_dump(mode="json"),
    }
    frozen_path(case_id).write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return record


NODE_COUNT_RANGES = {"easy": (4, 5), "medium": (6, 10), "hard": (10, 16)}

TOPOLOGY_RULES_PROMPT = (
    "【拓扑与编码文件边界规则（必须遵守）】\n"
    "- 多个 CoderAgent 若都在修改同一个入口文件（solution.py 或 app/main.py），必须串行依赖（后面的编码节点 depends_on 前一个编码节点），"
    "严禁两个无依赖关系的并行 CoderAgent 节点同时修改同一个入口文件；后序编码节点在上游完整代码基础上完善并输出完整入口文件。\n"
    "- 对复杂 FastAPI 服务，非入口子模块（如独立鉴权/限流/业务算法模块）可交给并行 CoderAgent 写到各自独立的子模块 .py 文件，"
    "并在 goal_description 中写明具体子模块路径（如 app/services.py），最后由一个集成编码节点汇总并输出完整 app/main.py。\n"
    "- 测试节点 TesterAgent 依赖全部编码节点，审查文档节点 DocReviewerAgent 依赖测试节点。PlannerAgent 节点非必需，仅在需要需求拆分时保留。"
)


def prepare_frozen_dag(dag: DagSpec, case: dict[str, Any]) -> DagSpec:
    """Deterministic topology hygiene + public contract injection (§9.1, §9.3).

    Pure topology-preserving edits (every added edge u->v satisfies topo_pos(u) < topo_pos(v),
    so Kahn acyclicity is mathematically guaranteed):
      - module cases: chain all CoderAgent nodes in topo order (they all build solution.py);
      - fastapi cases: chain CoderAgent nodes that write app/main.py among themselves;
      - every TesterAgent node depends on all preceding CoderAgent nodes;
      - inject public contract_prompt into Designer/Coder/Tester extra_constraints.
    """
    topo = analyze_dag(dag)
    pos = {nid: i for i, nid in enumerate(topo.order)}
    by_id = {n.node_id: n for n in dag.nodes}

    coders = [by_id[nid] for nid in topo.order if by_id[nid].preferred_role == "CoderAgent"]
    if case["kind"] == "module":
        chain_targets = coders
    else:
        entry = case["expected_file"]
        entry_coders = [
            n for n in coders
            if entry in (n.goal_description + " " + (n.extra_constraints or ""))
        ]
        # Keep entry Coder chain, or chain all Coder nodes if none explicitly mention app/main.py
        chain_targets = entry_coders or coders

    def ancestors_of(nid: str) -> set[str]:
        seen: set[str] = set()
        stack = list(by_id[nid].depends_on)
        while stack:
            cur = stack.pop()
            if cur not in seen and cur in by_id:
                seen.add(cur)
                stack.extend(by_id[cur].depends_on)
        return seen

    for prev, cur in zip(chain_targets, chain_targets[1:]):
        if prev.node_id not in cur.depends_on and cur.node_id not in ancestors_of(prev.node_id):
            cur.depends_on.append(prev.node_id)

    # Guarantee every Coder has at least one downstream Tester. Trailing fix/merge Coder nodes
    # need an explicit regression Tester appended (never occurs for the 30 curated frozen DAGs).
    covered = set()
    for t in [n for n in dag.nodes if n.preferred_role == "TesterAgent"]:
        covered.add(t.node_id)
        covered |= ancestors_of(t.node_id)
    uncovered = [c.node_id for c in coders if c.node_id not in covered]
    if uncovered:
        from app.schemas.dag import TaskNode

        existing_ids = set(by_id.keys())
        reg_id = "regression_tester_auto"
        while reg_id in existing_ids:
            reg_id += "_1"
        dag.nodes.append(
            TaskNode(
                node_id=reg_id,
                title="回归测试与最终验收",
                goal_description=(
                    f"针对最终产出的 {case['expected_file']} 重新运行全部单元测试与边界测试，"
                    "核验公开接口契约、返回值与异常处理均符合需求。"
                ),
                required_tags=["testing", "debug"],
                preferred_role="TesterAgent",
                depends_on=list(uncovered),
                max_retries=3,
            )
        )
        by_id[reg_id] = dag.nodes[-1]

    # Every Tester depends on all preceding non-conflicting Coder nodes (ancestor check prevents cycles)
    for t in [n for n in dag.nodes if n.preferred_role == "TesterAgent"]:
        for c in coders:
            if c.node_id != t.node_id and c.node_id not in t.depends_on and t.node_id not in ancestors_of(c.node_id):
                t.depends_on.append(c.node_id)

    contract = str(case.get("contract_prompt") or "").strip()
    marker = "【精确接口契约】"
    for n in dag.nodes:
        n.status = n.status.__class__("PENDING")
        n.retry_count = 0
        n.assigned_agent_id = None
        n.critic_score = None
        n.blocked_by_hitl = False
        n.hitl_reason = None
        n.output_ref = None
        n.context_version = 1
        n.row_version = 1
        if n.preferred_role in ("DesignerAgent", "CoderAgent", "TesterAgent") and contract and marker not in (n.extra_constraints or ""):
            base = (n.extra_constraints or "").strip()
            n.extra_constraints = (base + "\n" if base else "") + f"{marker}{contract}"

    dag.root_goal = case["requirement"]
    analyze_dag(dag)  # Kahn verification (raises on cycle)
    return dag


async def ensure_frozen_dag(
    case_id: str, llm: LLMClient, settings: AppSettings, *, force: bool = False
) -> dict[str, Any]:
    existing = load_frozen_dag_spec_dict(case_id)
    if existing is not None and not force:
        return existing
    case = get_case(case_id)
    planner = Planner(llm, settings=settings, min_nodes=3, max_nodes=16)
    lo, hi = NODE_COUNT_RANGES[case["level"]]
    planner_input = (
        f"{case['requirement']}\n\n"
        f"【子任务数量要求】本题属于 {case['level']} 难度，子任务总数必须控制在 {lo}～{hi} 个（含设计、编码、测试、文档审查节点），不要超过或低于该范围。\n"
        f"{TOPOLOGY_RULES_PROMPT}\n"
        f"【工程接口约定】{case['signature_hint']}"
    )
    last_dag: DagSpec | None = None
    last_model = settings.model_main
    last_attempts = 1
    for extra_note in ("", "\n上次生成的子任务数量不在规定范围内，请严格重新拆解到要求数量区间。"):
        res = await planner.decompose(planner_input + extra_note, root_goal_hint=case["requirement"])
        dag = prepare_frozen_dag(res.dag, case)
        last_dag, last_model, last_attempts = dag, (getattr(res, "model", None) or settings.model_main), (getattr(res, "attempts", 1) or 1)
        if lo <= len(dag.nodes) <= hi:
            break
    assert last_dag is not None
    save_frozen_dag(case_id, last_dag, model=last_model, attempts=last_attempts)
    return last_dag.model_dump(mode="json")
