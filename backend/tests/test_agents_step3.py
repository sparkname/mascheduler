"""BaseAgent & 5-role template, artifact convention, cache token non-duplication, Tester formula."""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.agents.artifacts import ArtifactStore
from app.agents.base_agent import AgentServices, attach_job_id
from app.agents.roles import CoderAgent, TesterAgent
from app.core.config import AppSettings
from app.db.models import ExecutionLog
from app.db.session import create_engine, create_session_factory, create_redis_client
from app.llm.deepseek_client import LLMResult
from app.sandbox import SandboxRunner
from app.schemas.dag import TaskNode
from app.schemas.envelope import TokenUsage
from app.scheduler.cache import ResultCache
from app.sandbox.docker_runner import DockerSandboxRunner, SANDBOX_IMAGE


class ScriptedLLM:
    def __init__(self, responder):
        self.responder = responder
        self.calls = 0

    def model_for(self, tier: str) -> str:
        return f"test-model-{tier}"

    async def chat(self, messages, **kwargs):
        self.calls += 1
        content = self.responder(messages, kwargs)
        usage = TokenUsage(prompt_tokens=100, completion_tokens=50, cached_tokens=20, total_tokens=150)
        return LLMResult(content=content, model=kwargs.get("model") or "test-model", token_usage=usage, cost_yuan=0.001)


@pytest.fixture
async def services(tmp_path):
    settings = AppSettings(_env_file=None, cache_enabled=True)
    engine = create_engine(settings.database_url)
    sf = create_session_factory(engine)
    redis = create_redis_client(settings.redis_url)
    cache = ResultCache(redis, settings=settings, enabled=True)
    artifacts = ArtifactStore(settings, root=tmp_path)
    sandbox = SandboxRunner(settings)
    svc_bundle = (services_obj := AgentServices(llm=None, artifacts=artifacts, cache=cache, sandbox=sandbox, session_factory=sf, redis=redis, settings=settings))
    yield svc_bundle, tmp_path
    await redis.aclose()
    await engine.dispose()


@pytest.mark.asyncio
async def test_coder_artifact_convention_cache_and_envelope(services):
    svc, root = services
    task_id = f"job_test_{uuid.uuid4().hex[:8]}"

    def responder(messages, kwargs):
        return (
            '{"summary": "实现 clean_text", "files": [{"path": "solution.py", '
            '"content": "def clean_text(t):\\n    return t.strip()\\n"}]}'
        )

    llm = ScriptedLLM(responder)
    svc.llm = llm  # type: ignore[assignment]

    node = attach_job_id(
        TaskNode(node_id="B", title="编码", goal_description=f"实现 clean_text {uuid.uuid4().hex[:8]}", required_tags=["python"]),
        task_id,
    )
    agent = CoderAgent("CoderAgent-1")
    r1 = await agent.execute(node, {}, svc)
    assert r1.passed and r1.cache_hit is False
    assert Path(r1.artifact_dir).resolve() == (root / task_id / "B").resolve()

    disk_file = root / task_id / "B" / "solution.py"
    assert disk_file.exists()
    assert "clean_text" in disk_file.read_text(encoding="utf-8")
    assert (root / task_id / "B" / "manifest.json").exists()
    assert (root / task_id / "B" / "message_envelope.json").exists()
    assert r1.envelope is not None and r1.envelope.msg_type == "RESP"
    assert r1.envelope.token_usage.prompt_tokens == 100

    # Second identical call should hit Redis result cache -> skip LLM, 0 tokens on cache hit
    r2 = await agent.execute(node, {}, svc)
    assert r2.cache_hit is True
    assert llm.calls == 1
    assert r2.token_usage.total_tokens == 0

    # Check envelope logs exist in MySQL and no token double counting on AGENT_RUN rows
    async with svc.session_factory() as db:
        rows = (
            (await db.execute(select(ExecutionLog).where(ExecutionLog.job_id == task_id, ExecutionLog.action == "AGENT_RUN")))
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert all(r.envelope_json is not None for r in rows)
        assert all(r.prompt_tokens == 0 for r in rows)


@pytest.mark.asyncio
async def test_tester_critic_formula_and_collection_error(services):
    if not DockerSandboxRunner.is_available(SANDBOX_IMAGE):
        pytest.skip("Docker sandbox unavailable")
    svc, _root = services

    clean_code = "def clean_text(t: str) -> str:\n    if not isinstance(t, str):\n        raise TypeError()\n    return ' '.join(t.split())\n"
    test_code = (
        "from solution import clean_text\n"
        "def test_ok():\n    assert clean_text('  a   b ') == 'a b'\n"
        "def test_empty():\n    assert clean_text('') == ''\n"
    )
    import json as _json
    llm = ScriptedLLM(lambda m, k: _json.dumps({"summary": "t", "test_code": test_code, "boundary_score": 0.8}))
    svc.llm = llm  # type: ignore[assignment]

    tester = TesterAgent("TesterAgent-1")
    tnode = TaskNode(node_id="T", title="测试", goal_description="测试 clean_text", required_tags=["testing"])
    up = {"B": {"summary": "code", "files": {"solution.py": clean_code}}}
    res = await tester.execute(tnode, up, svc)
    # pytest pass_rate = 1.0, boundary_score = 0.8 -> score = 0.7*1.0 + 0.3*0.8 = 0.94
    assert res.passed is True
    assert res.critic_score == pytest.approx(0.94, abs=1e-4)
    assert res.envelope is not None and res.envelope.msg_type == "CRITIC"
    assert (svc.artifacts.root.parent / "nonexistent").exists() is False

    # Collection error -> critic_score forced 0.0, passed=False even if LLM boundary_score is high
    llm_bad = ScriptedLLM(lambda m, k: _json.dumps({"summary": "t", "test_code": "import nonexistent_pkg_xyz\n", "boundary_score": 1.0}))
    svc.llm = llm_bad  # type: ignore[assignment]
    tnode2 = tnode.model_copy(deep=True)
    tnode2.context_version = 99
    res2 = await tester.execute(tnode2, up, svc)
    assert res2.passed is False
    assert res2.critic_score == 0.0
    assert res2.envelope.msg_type == "ERROR"
