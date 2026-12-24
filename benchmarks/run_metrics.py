"""Per-run objective metric collection + sealed terminal exam (§9.4)."""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any

from sqlalchemy import select

from app.db.models import ExecutionLog, Job, TaskNodeRow

from scorer import SealedExamRunner, assemble_project_files

ALL_AGENT_IDS = [
    "CoderAgent-1",
    "CoderAgent-2",
    "DesignerAgent-1",
    "DocReviewerAgent-1",
    "PlannerAgent-1",
    "TesterAgent-1",
]
TERMINAL_NODE_STATUSES = {"SUCCESS", "FAILED", "SKIPPED", "WAITING_HUMAN"}


def jain_index(values: list[float]) -> float:
    vals = [max(0.0, float(v)) for v in values]
    if not vals or sum(vals) == 0:
        return 1.0
    s = sum(vals)
    sq = sum(v * v for v in vals)
    return (s * s) / (len(vals) * sq)


def _eid_ts(eid: Any) -> float:
    s = eid.decode() if isinstance(eid, bytes) else str(eid)
    try:
        return int(s.split("-")[0]) / 1000.0
    except Exception:
        return 0.0


def node_intervals_from_events(raw_entries: list[tuple[Any, dict]]) -> list[dict[str, Any]]:
    """Extract per-attempt [start, end] intervals from Redis Stream entries.

    Each raw entry is (entry_id, fields_dict). Handles bytes or str keys/values.
    """
    events: list[tuple[float, int, dict]] = []
    for idx, (eid, fields) in enumerate(raw_entries):
        # Normal redis-py xrange returns (eid, {field: value}); tolerate raw bytes/JSON payloads too.
        if isinstance(fields, (bytes, bytearray, str)):
            try:
                decoded = json.loads(fields.decode() if isinstance(fields, (bytes, bytearray)) else fields)
            except Exception:
                decoded = {}
            norm = {"data": json.dumps(decoded, ensure_ascii=False)} if isinstance(decoded, dict) else {}
        elif isinstance(fields, dict):
            norm = {}
            for k, v in fields.items():
                ks = k.decode() if isinstance(k, bytes) else str(k)
                vs = v.decode() if isinstance(v, bytes) else v
                norm[ks] = vs
        else:
            norm = {}
        data = norm.get("data", "{}")
        if isinstance(data, (bytes, str)):
            try:
                payload = json.loads(data)
            except Exception:
                payload = {}
        else:
            payload = {}
        ts = _eid_ts(eid)
        events.append((ts, idx, payload))
    events.sort(key=lambda x: (x[0], x[1]))

    open_runs: dict[str, tuple[float, str]] = {}
    intervals: list[dict[str, Any]] = []
    for ts, _idx, p in events:
        if p.get("event") != "node_status_changed":
            continue
        nid = p.get("node_id")
        if not nid:
            continue
        to_s = str(p.get("to_status") or "")
        if to_s == "RUNNING":
            aid = str(p.get("agent_id") or "")
            if not aid and nid in open_runs:
                aid = open_runs[nid][1]
            open_runs[nid] = (ts, aid)
        else:
            prev = open_runs.pop(nid, None)
            if prev is not None and ts >= prev[0]:
                intervals.append({"node_id": nid, "agent_id": prev[1], "start_ts": prev[0], "end_ts": ts, "duration_sec": round(ts - prev[0], 4)})
    return sorted(intervals, key=lambda x: (x["start_ts"], x["node_id"]))


async def collect_sealed_metrics(
    *,
    session_factory,
    redis,
    job_id: str,
    case_id: str,
    exam_runner: SealedExamRunner,
    run_key: str,
) -> dict[str, Any]:
    async with session_factory() as db:
        job = await db.get(Job, job_id)
        nodes = (await db.execute(select(TaskNodeRow).where(TaskNodeRow.job_id == job_id))).scalars().all()
        logs = (
            (
                await db.execute(
                    select(
                        ExecutionLog.action,
                        ExecutionLog.agent_id,
                        ExecutionLog.prompt_tokens,
                        ExecutionLog.completion_tokens,
                        ExecutionLog.cached_tokens,
                        ExecutionLog.cost_yuan,
                    ).where(ExecutionLog.job_id == job_id)
                )
            ).all()
        )

    node_dicts = []
    for n in nodes:
        defn = n.definition_json or {}
        node_dicts.append(
            {
                "node_id": n.node_id,
                "preferred_role": defn.get("preferred_role") or "",
                "depends_on": defn.get("depends_on") or [],
                "status": n.status,
                "retry_count": int(n.retry_count or 0),
                "output_json": n.output_json or {},
                "finished_at": n.finished_at.isoformat() if n.finished_at else "",
            }
        )

    project_files = assemble_project_files(node_dicts)
    exam = await asyncio.to_thread(exam_runner.score, case_id, project_files, run_key=run_key)

    # Token breakdown (rows with nonzero LLM usage only -> AGENT_RUN/DISPATCH_REQ never double counted)
    prompt_tokens = sum(int(r[2] or 0) for r in logs)
    completion_tokens = sum(int(r[3] or 0) for r in logs)
    cached_tokens = sum(int(r[4] or 0) for r in logs)
    uncached_prompt_tokens = max(0, prompt_tokens - cached_tokens)
    total_tokens = prompt_tokens + completion_tokens
    cost_from_logs = sum(float(r[5] or 0.0) for r in logs)
    cost_yuan = round(cost_from_logs, 8)
    llm_calls = sum(1 for r in logs if int(r[2] or 0) > 0 or int(r[3] or 0) > 0)

    # Dispatch counts from REQ envelopes
    dispatch_counts = Counter(str(r[1]) for r in logs if r[0] == "DISPATCH_REQ" and r[1])

    # Stream intervals for exact per-attempt busy times & Gantt data
    raw_entries = await redis.xrange(f"sse:stream:{job_id}", min="-", max="+")
    intervals = node_intervals_from_events(raw_entries)
    busy_by_agent: Counter = Counter()
    for it in intervals:
        busy_by_agent[it["agent_id"]] += float(it["duration_sec"])
    coder1_busy = round(float(busy_by_agent.get("CoderAgent-1", 0.0)), 3)
    coder2_busy = round(float(busy_by_agent.get("CoderAgent-2", 0.0)), 3)
    jain_coder_time = round(jain_index([coder1_busy, coder2_busy]), 6)
    jain_coder_count = round(jain_index([float(dispatch_counts.get("CoderAgent-1", 0)), float(dispatch_counts.get("CoderAgent-2", 0))]), 6)
    jain_dispatch_all = round(jain_index([float(dispatch_counts.get(a, 0)) for a in ALL_AGENT_IDS]), 6)

    executed = [n for n in node_dicts if n["status"] in ("SUCCESS", "FAILED", "WAITING_HUMAN") or n["retry_count"] > 0]
    first_pass_cnt = sum(1 for n in executed if n["status"] == "SUCCESS" and n["retry_count"] == 0)
    retry_total = sum(n["retry_count"] for n in node_dicts)
    succ_nodes = sum(1 for n in node_dicts if n["status"] == "SUCCESS")

    makespan = 0.0
    if job is not None and job.started_at is not None:
        end = job.finished_at or job.started_at
        makespan = max(0.0, (end - job.started_at).total_seconds())
    elif intervals:
        makespan = max(0.0, max(i["end_ts"] for i in intervals) - min(i["start_ts"] for i in intervals))

    return {
        "task_id": job_id,
        "job_status": str(job.status) if job is not None else "UNKNOWN",
        "success": bool(exam["success"]),
        "job_success": bool(job is not None and job.status == "SUCCESS"),
        "case_score": float(exam["case_score"]),
        "pytest_pass_rate": float(exam["pytest_pass_rate"]),
        "pytest_passed": int(exam.get("pytest_passed") or 0),
        "pytest_total": int(exam.get("pytest_total") or 0),
        "pytest_collection_error": bool(exam.get("pytest_collection_error")),
        "acceptance_pass_rate": float(exam["acceptance_pass_rate"]),
        "static_rule_score": float(exam["static_rule_score"]),
        "score_mode": "sealed_case_score_v1",
        "first_pass_rate": round(first_pass_cnt / len(executed), 6) if executed else 0.0,
        "executed_nodes": len(executed),
        "total_nodes": len(node_dicts),
        "success_nodes": succ_nodes,
        "retry_total": retry_total,
        "avg_retry": round(retry_total / len(node_dicts), 6) if node_dicts else 0.0,
        "makespan_sec": round(makespan, 3),
        "prompt_tokens": prompt_tokens,
        "uncached_prompt_tokens": uncached_prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "llm_calls": llm_calls,
        "cost_yuan": cost_yuan,
        "jain_coder": jain_coder_time,
        "jain_coder_count": jain_coder_count,
        "jain_dispatch_all": jain_dispatch_all,
        "coder1_busy_sec": coder1_busy,
        "coder2_busy_sec": coder2_busy,
        "per_agent_dispatches": {aid: int(dispatch_counts.get(aid, 0)) for aid in ALL_AGENT_IDS},
        "project_file_list": sorted(project_files.keys()),
        "exam_workdir": exam.get("exam_workdir"),
        "exam_error": exam.get("exam_error", ""),
        "acceptance_items_brief": [
            {"name": x.get("name"), "passed": x.get("passed")} for x in exam.get("acceptance_items", [])
        ],
        "intervals_json": intervals,
    }
