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


async def ensure_frozen_dag(
    case_id: str, llm: LLMClient, settings: AppSettings
) -> dict[str, Any]:
    existing = load_frozen_dag_spec_dict(case_id)
    if existing is not None:
        return existing
    case = get_case(case_id)
    planner = Planner(llm, settings=settings)
    planner_input = f"{case['requirement']}\n\n【工程接口约定】{case['signature_hint']}"
    res = await planner.decompose(planner_input, root_goal_hint=case["requirement"])
    dag = res.dag
    dag.root_goal = case["requirement"]
    # Ensure downstream code/test goals reference the agreed module file so tests look in the right place
    for n in dag.nodes:
        if case["expected_file"] not in n.goal_description and any(
            tag in {"coding", "python", "testing", "debug"} for tag in n.required_tags
        ):
            n.goal_description = f"{n.goal_description}（涉及核心代码文件 {case['expected_file']}）"
    save_frozen_dag(
        case_id,
        dag,
        model=getattr(res, "model", None) or settings.model_main,
        attempts=getattr(res, "attempts", 1) or 1,
    )
    return dag.model_dump(mode="json")
