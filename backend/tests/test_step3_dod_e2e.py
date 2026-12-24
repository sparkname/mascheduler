"""Step 3 DoD end-to-end verification:
7-node DAG (A->B->D and C->E->F converge to G) with fault injection at B:
- B fails via sandbox pytest -> retries -> WAITING_HUMAN
- D (and G) marked blocked_by_hitl, never executed; C->E->F branch continues to SUCCESS
- POST /resume edits B goal_description & sets manual_agent_id=CoderAgent-2
- Only B and (unexecuted) downstream rerun; A, C, E, F zero rerun; final Job SUCCESS
- Second resume returns HTTP 409

Runs both with deterministic scripted LLM (fast repeatability) and live SiliconFlow cloud models.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import ExecutionLog, TaskNodeRow
from app.llm.deepseek_client import LLMResult
from app.main import create_app
from app.schemas.envelope import TokenUsage


PRESET_B_CODE = (
    "def clean_text(text: str) -> str:\n"
    "    if not isinstance(text, str):\n"
    "        raise TypeError('text must be a string')\n"
    "    return ' '.join(text.split())\n"
)

PRESET_TEST_CODE = (
    "import pytest\n"
    "from solution import clean_text\n\n"
    "def test_normal_whitespace():\n"
    "    assert clean_text('  hello   world\\n foo\\t bar  ') == 'hello world foo bar'\n\n"
    "def test_empty_and_all_space():\n"
    "    assert clean_text('') == ''\n"
    "    assert clean_text('     ') == ''\n\n"
    "def test_non_str_raises():\n"
    "    with pytest.raises(TypeError):\n"
    "        clean_text(123)\n"
)


class DeterministicLLM:
    """Scripted LLM mimicking all 5 role JSON contracts; tracks call count by model."""

    def __init__(self):
        self.calls: list[dict] = []

    def model_for(self, tier: str) -> str:
        return f"mock-{tier}"

    async def chat(self, messages, **kwargs):
        self.calls.append(kwargs)
        sys_text = (messages[0]["content"] if messages else "")
        user_text = "\n".join(m["content"] for m in messages[1:])
        if "项目规划师 PlannerAgent" in sys_text:
            content = json.dumps({"summary": "规划已生成", "plan_markdown": "# 计划\n1. 设计\n2. 实现\n3. 验收", "milestones": ["m1", "m2"]}, ensure_ascii=False)
        elif "系统设计师 DesignerAgent" in sys_text:
            content = json.dumps({"summary": "接口设计完成", "design_markdown": "# 设计\n`clean_text(text: str) -> str` 去除首尾空白并压缩连续空白。", "sql_schema": ""}, ensure_ascii=False)
        elif "测试与验证工程师 TesterAgent" in sys_text:
            content = json.dumps({"summary": "边界测试已编写", "test_code": PRESET_TEST_CODE, "boundary_score": 0.95, "issues": []}, ensure_ascii=False)
        elif "代码审查与文档工程师 DocReviewerAgent" in sys_text:
            content = json.dumps({"summary": "审查通过", "review_markdown": "# README\n模块安全、接口清晰。", "security_score": 0.92, "issues": []}, ensure_ascii=False)
        else:
            # CoderAgent
            content = json.dumps({"summary": "已实现 clean_text", "files": [{"path": "solution.py", "content": PRESET_B_CODE}], "dependencies": [], "self_score": 0.9}, ensure_ascii=False)
        return LLMResult(
            content=content,
            model=kwargs.get("model") or "mock-main",
            token_usage=TokenUsage(prompt_tokens=120, completion_tokens=80, total_tokens=200),
            cost_yuan=0.0005,
        )


async def _poll_until(client: httpx.AsyncClient, task_id: str, predicate, timeout: float = 120.0, interval: float = 0.5) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = await client.get(f"/api/tasks/{task_id}")
        r.raise_for_status()
        last = r.json()
        if predicate(last):
            return last
        await asyncio.sleep(interval)
    raise AssertionError(f"轮询超时，最后状态: job={last.get('status')}, nodes={[(n['node_id'], n['status'], n['blocked_by_hitl']) for n in last.get('nodes', [])]}")


async def _run_dod_flow(client: httpx.AsyncClient, task_id: str) -> dict:
    # 1. Inject fault on B BEFORE starting the job
    rf = await client.post(f"/api/tasks/{task_id}/inject_fault", json={"node_id": "B", "mode": "always_fail_tests"})
    assert rf.status_code == 200 and rf.json()["ok"] is True

    rs = await client.post(f"/api/tasks/{task_id}/start")
    assert rs.status_code == 200

    # 2. Wait until B is WAITING_HUMAN, C/E/F finished SUCCESS and job reaches WAITING_HUMAN aggregate
    def hitl_reached(snap):
        by_id = {n["node_id"]: n for n in snap["nodes"]}
        return (
            len(by_id) == 7
            and by_id["B"]["status"] == "WAITING_HUMAN"
            and all(by_id[k]["status"] == "SUCCESS" for k in ("A", "C", "E", "F"))
            and snap["status"] == "WAITING_HUMAN"
        )

    snap = await _poll_until(client, task_id, hitl_reached, timeout=150.0)
    by_id = {n["node_id"]: n for n in snap["nodes"]}

    # D blocked by B's HITL; neither D nor G ever executed
    assert by_id["D"]["status"] == "PENDING"
    assert by_id["D"]["blocked_by_hitl"] is True
    assert by_id["G"]["status"] == "PENDING"
    assert by_id["D"]["run_count"] == 0 and by_id["G"]["run_count"] == 0

    # Other branch C -> E -> F ran completely and successfully, exactly once
    for nid in ("A", "C", "E", "F"):
        assert by_id[nid]["status"] == "SUCCESS"
        assert by_id[nid]["run_count"] == 1, f"{nid} should run once, got {by_id[nid]['run_count']}"

    # Snapshot checks (reason, prompt, affected_downstream, retry_history, Redis hot cache)
    b_snap = snap["hitl_snapshots"].get("B")
    assert b_snap is not None
    assert b_snap["affected_downstream"] == ["D", "G"]
    assert len(b_snap["retry_history"]) >= 1
    assert b_snap["reason"]

    # Check SSE stream persisted in Redis Stream (hitl_required + node_retry + hitl events)
    pre_b_runs = by_id["B"]["run_count"]
    pre_acef_runs = {k: by_id[k]["run_count"] for k in ("A", "C", "E", "F")}
    assert pre_b_runs >= 2  # initial + at least 1 L1 business retry

    # 3. Resume B: modify goal_description + manual_agent_id=CoderAgent-2
    r_res = await client.post(
        f"/api/tasks/{task_id}/resume",
        json={
            "node_id": "B",
            "goal_description": "实现 solution.py 的 clean_text(text: str) -> str：去除首尾空白并压缩内部连续空白为单个空格，非字符串输入抛出 TypeError。",
            "manual_agent_id": "CoderAgent-2",
        },
    )
    assert r_res.status_code == 200, r_res.text
    body = r_res.json()
    assert body["ok"] is True and body["rerun_scope"] >= 2
    assert body["rerun_nodes"][0] == "B" and "D" in body["rerun_nodes"]

    # 4. Double-click resume again -> HTTP 409
    r_again = await client.post(f"/api/tasks/{task_id}/resume", json={"node_id": "B"})
    assert r_again.status_code == 409

    # 5. Wait for whole Job SUCCESS
    final = await _poll_until(client, task_id, lambda s: s["status"] == "SUCCESS", timeout=150.0)
    f_by_id = {n["node_id"]: n for n in final["nodes"]}
    assert all(n["status"] == "SUCCESS" for n in final["nodes"])

    # 6. Verify zero rerun of A, C, E, F (and B/D reran, B resumed on CoderAgent-2)
    for nid in ("A", "C", "E", "F"):
        assert f_by_id[nid]["run_count"] == pre_acef_runs[nid], f"{nid} was rerun unexpectedly!"
    assert f_by_id["B"]["run_count"] > pre_b_runs
    assert f_by_id["D"]["run_count"] == 1  # D never ran before, runs once after B succeeds
    assert f_by_id["G"]["run_count"] == 1  # G first execution after dependencies D & F succeed

    return final


@pytest.mark.asyncio
async def test_step3_dod_7node_mock_llm():
    app = create_app()
    async with app.router.lifespan_context(app):
        # Swap engine LLM with deterministic script (no external API dependency for CI repeatability)
        mock_llm = DeterministicLLM()
        app.state.engine.llm = mock_llm  # type: ignore[assignment]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/api/tasks",
                json={
                    "requirement": "HITL 7节点 DoD 测试（脚本化模型）",
                    "policy": "Ours",
                    "preset_dag_id": "hitl_7node",
                    "auto_start": False,
                    "cache_enabled": False,
                },
            )
            assert r.status_code == 200
            task_id = r.json()["task_id"]
            final = await _run_dod_flow(client, task_id)
            assert final["status"] == "SUCCESS"

            # Verify resumed B ran on CoderAgent-2 (AGENT_RUN logs after last HITL_RESUME)
            async with app.state.session_factory() as db:
                logs = (
                    (await db.execute(select(ExecutionLog).where(ExecutionLog.job_id == task_id).order_by(ExecutionLog.id)))
                    .scalars()
                    .all()
                )
                resume_log_ids = [lg.id for lg in logs if lg.action == "HITL_RESUME"]
                assert resume_log_ids
                last_resume_id = max(resume_log_ids)
                post_b_agents = {
                    lg.agent_id for lg in logs
                    if lg.id > last_resume_id and lg.node_id == "B" and lg.action == "AGENT_RUN"
                }
                assert post_b_agents == {"CoderAgent-2"}

            # Verify Redis Stream contains full HITL event lifecycle
            raw_entries = await app.state.redis.xrange(f"sse:stream:{task_id}")
            events_seen = {fields["event"] for _eid, fields in raw_entries}
            assert {"dag_initialized", "node_status_changed", "node_retry", "hitl_required", "hitl_resolved", "task_finished"} <= events_seen


@pytest.mark.asyncio
async def test_step3_auto_hitl_false_fail_and_skip():
    """In unattended batch mode, reaching L3 marks node FAILED and downstream SKIPPED while independent branch succeeds."""
    app = create_app()
    async with app.router.lifespan_context(app):
        app.state.engine.llm = DeterministicLLM()  # type: ignore[assignment]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            dag = {
                "root_goal": "auto_hitl=false test",
                "nodes": [
                    {"node_id": "X", "title": "必败编码", "goal_description": "实现 clean_text(text: str) -> str", "required_tags": ["python"], "preferred_role": "CoderAgent", "depends_on": [], "max_retries": 1},
                    {"node_id": "Y", "title": "X的下游", "goal_description": "测试 X", "required_tags": ["testing"], "preferred_role": "TesterAgent", "depends_on": ["X"], "max_retries": 1},
                    {"node_id": "Z", "title": "独立分支", "goal_description": "独立规划任务", "required_tags": ["planning"], "preferred_role": "PlannerAgent", "depends_on": [], "max_retries": 1},
                ],
            }
            r = await client.post("/api/tasks", json={"requirement": "auto_hitl=false", "preset_dag": dag, "auto_start": False, "auto_hitl": False, "cache_enabled": False})
            tid = r.json()["task_id"]
            # X fails self-check due to fault injection; Y downstream must be SKIPPED; Z must still succeed
            await client.post(f"/api/tasks/{tid}/inject_fault", json={"node_id": "X", "mode": "always_fail_tests"})
            await client.post(f"/api/tasks/{tid}/start")
            final = await _poll_until(client, tid, lambda s: s["status"] in ("FAILED", "PARTIAL_SUCCESS", "SUCCESS") and all(n["status"] in ("SUCCESS", "FAILED", "SKIPPED") for n in s["nodes"]), timeout=90.0)
            by_id = {n["node_id"]: n for n in final["nodes"]}
            assert by_id["X"]["status"] == "FAILED"
            assert by_id["Y"]["status"] == "SKIPPED"
            assert by_id["Z"]["status"] == "SUCCESS"
            # No WAITING_HUMAN nodes created in batch mode
            assert not any(n["status"] == "WAITING_HUMAN" for n in final["nodes"])


@pytest.mark.asyncio
@pytest.mark.skipif(not get_settings().main_chat_key_ready, reason="未配置真实对话 Key")
async def test_live_cloud_dod_7node():
    """Full DoD against real SiliconFlow DeepSeek + bge-m3 + Docker sandbox + real resume API."""
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post(
                "/api/tasks",
                json={
                    "requirement": "HITL 7节点 DoD 真实云端测试",
                    "policy": "Ours",
                    "preset_dag_id": "hitl_7node",
                    "auto_start": False,
                    "cache_enabled": False,
                },
            )
            task_id = r.json()["task_id"]
            final = await _run_dod_flow(client, task_id)
            assert final["status"] == "SUCCESS"
            print(f"\n[LIVE DoD] task_id={task_id}, tokens={final['total_tokens']}, cost_yuan={final['cost_yuan']}, makespan={final['makespan_sec']}s")
