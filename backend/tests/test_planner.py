"""Planner unit tests (mock LLM) + live 10-phrasing stability test (§11 Step 2 DoD)."""
from __future__ import annotations

import json

import pytest

from app.core.config import AppSettings, get_settings
from app.core.exceptions import PlannerDecompositionError
from app.llm.deepseek_client import LLMClient, LLMResult
from app.llm.embedding import EmbeddingClient
from app.scheduler.allocator import Allocator, build_agent_pool
from app.scheduler.planner import Planner
from app.schemas.dag import TaskNode
from app.schemas.envelope import TokenUsage


def valid_dag_dict(prefix: str = "n") -> dict:
    return {
        "root_goal": "做一个简单的用户限流接口",
        "nodes": [
            {
                "node_id": f"{prefix}_design",
                "title": "接口设计",
                "goal_description": "设计限流接口的路径、参数与返回结构",
                "required_tags": ["api"],
                "preferred_role": "DesignerAgent",
                "depends_on": [],
            },
            {
                "node_id": f"{prefix}_code",
                "title": "编码实现",
                "goal_description": "实现限流核心逻辑",
                "required_tags": ["python", "coding"],
                "preferred_role": "Coder",
                "depends_on": [f"{prefix}_design"],
            },
            {
                "node_id": f"{prefix}_test",
                "title": "测试验证",
                "goal_description": "编写并运行限流测试",
                "required_tags": ["testing"],
                "preferred_role": "TesterAgent",
                "depends_on": [f"{prefix}_code"],
            },
            {
                "node_id": f"{prefix}_review",
                "title": "代码审查与文档",
                "goal_description": "审查安全规范并生成 README",
                "required_tags": ["review"],
                "preferred_role": "DocReviewerAgent",
                "depends_on": [f"{prefix}_test"],
            },
        ],
    }


class FakeLLM:
    """Duck-typed stand-in for LLMClient returning queued LLMResult contents."""

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.calls: list[list[dict]] = []
        self.settings = get_settings()

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        content = self.outputs.pop(0)
        return LLMResult(
            content=content,
            model="fake-main",
            token_usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
            cost_yuan=0.0006,
        )


@pytest.mark.asyncio
async def test_planner_repairs_invalid_json_and_role_alias_normalization():
    bad_json = "这不是JSON，只是个说明"
    good_json = json.dumps(valid_dag_dict(), ensure_ascii=False)
    fake = FakeLLM([bad_json, good_json])
    planner = Planner(fake, min_nodes=4)  # type: ignore[arg-type]
    res = await planner.decompose("实现一个用户限流接口")

    assert res.repair_count == 1 and res.attempts == 2
    assert len(res.dag.nodes) == 4
    # preferred_role "Coder" normalized to "CoderAgent"
    assert res.dag.nodes[1].preferred_role == "CoderAgent"
    # Kahn depth computed
    assert res.topo.depth[f"n_code"] == 1 and res.topo.depth[f"n_review"] == 3
    # Token usage accumulated across repair rounds
    assert res.token_usage.total_tokens == 300
    assert res.token_usage.prompt_tokens == 200
    # Feedback message sent on 2nd call contains error hint
    assert len(fake.calls) == 2
    assert "未通过" in fake.calls[1][-1]["content"] or "JSON" in fake.calls[1][-1]["content"]


@pytest.mark.asyncio
async def test_planner_cycle_detection_feedback_and_repair():
    cyc = valid_dag_dict()
    # Introduce cycle: design depends on code AND code depends on design
    cyc["nodes"][0]["depends_on"] = [f"{prefix}_code" for prefix in ["n"]]
    good = json.dumps(valid_dag_dict(), ensure_ascii=False)
    fake = FakeLLM([json.dumps(cyc, ensure_ascii=False), good])
    planner = Planner(fake, min_nodes=4)  # type: ignore[arg-type]
    res = await planner.decompose("测试环检测自修复")

    assert res.repair_count == 1
    fb = fake.calls[1][-1]["content"]
    assert "环" in fb and "n_design" in fb and "n_code" in fb
    # Repaired DAG is acyclic with expected linear depth
    assert res.topo.depth["n_review"] == 3


@pytest.mark.asyncio
async def test_planner_raises_after_two_repairs_exhausted():
    bad = json.dumps({"nodes": [{"node_id": "x"}]})  # invalid DagSpec
    fake = FakeLLM([bad, bad, bad])
    planner = Planner(fake, min_nodes=4)  # type: ignore[arg-type]
    with pytest.raises(PlannerDecompositionError):
        await planner.decompose("不可能的拆解")
    assert len(fake.calls) == 3  # 1 initial + 2 repairs


# ============================================================================
# Live tests (require positive SiliconFlow balance)
# ============================================================================

@pytest.mark.asyncio
@pytest.mark.skipif(
    not get_settings().has_siliconflow_key,
    reason="未配置硅基流动 Key",
)
async def test_live_planner_10_phrasings_stability():
    """§11 Step 2: 用 10 个不同表述的需求测 Planner 拆解稳定性（真实云端调用）。"""
    settings = get_settings()
    llm = LLMClient(settings)
    planner = Planner(llm, settings=settings, max_repairs=2, min_nodes=4, max_nodes=16)

    prompts = [
        "帮我做一个简单的滑动窗口限流器，要能支持不同用户 key 独立计数",
        "我想写一个命令行用的 CSV 文件清洗合并工具，按主键把两张表拼起来",
        "请给我设计并实现一个带 TTL 过期机制的 LRU 缓存模块",
        "开发一个把中文金额大小写互转的库，能处理元和角分",
        "做一个短网址生成和跳转解析的服务后端核心逻辑",
        "实现一个对称加解密工具，要求密文防篡改、不能写死密钥",
        "帮我写一个解析 Nginx 访问日志并统计状态码和 Top 接口的脚本",
        "实现 JSON 嵌套结构拍平成点号路径以及反向还原的功能",
        "做一个带优先级抢占和延迟执行的任务队列模块",
        "写一个简单的用户注册登录接口，带密码加盐哈希和 JWT 校验",
    ]

    results = []
    for idx, req in enumerate(prompts, start=1):
        res = await planner.decompose(req)
        assert 4 <= len(res.dag.nodes) <= 16
        roles_used = {n.preferred_role for n in res.dag.nodes}
        assert roles_used <= {
            "PlannerAgent", "DesignerAgent", "CoderAgent", "TesterAgent", "DocReviewerAgent"
        }
        # Kahn already validated acyclicity inside Planner
        assert len(res.topo.order) == len(res.dag.nodes)
        results.append(
            {
                "idx": idx,
                "nodes": len(res.dag.nodes),
                "repairs": res.repair_count,
                "roles": sorted(r for r in roles_used if r),
                "tokens": res.token_usage.total_tokens,
                "cost_yuan": res.cost_yuan,
            }
        )
        print(f"  [Live Planner {idx}/10] {req[:18]}... -> nodes={len(res.dag.nodes)}, repairs={res.repair_count}")

    total_cost = sum(r["cost_yuan"] for r in results)
    print(f"\n10-phrasing live stability: 10/10 succeeded, total cost = ¥{total_cost:.4f}")
    assert len(results) == 10


@pytest.mark.asyncio
@pytest.mark.skipif(
    not get_settings().has_siliconflow_key,
    reason="未配置硅基流动 Key",
)
async def test_live_sem_bge_m3_scores_and_redis_embedding_cache():
    import redis.asyncio as aioredis

    settings = get_settings()
    r = aioredis.from_url("redis://127.0.0.1:6379/15", decode_responses=True)
    try:
        await r.ping()
    except Exception:
        await r.aclose()
        pytest.skip("Redis 未连接")
    try:
        emb = EmbeddingClient(settings, redis_client=r)
        alloc = Allocator(settings=settings, embedding_client=emb)
        node = TaskNode(
            node_id="n_py",
            title="Python编码",
            goal_description="使用 Python 实现一个高效的排序算法模块，包含快速排序与单元测试",
            required_tags=["python", "coding", "algorithm"],
        )
        pool = build_agent_pool()
        coder = next(c for c in pool if c.role == "CoderAgent")
        reviewer = next(c for c in pool if c.role == "DocReviewerAgent")

        s_coder = await alloc.compute_sem(coder, node)
        s_reviewer = await alloc.compute_sem(reviewer, node)
        print(f"\nLive Sem(bge-m3): coder={s_coder:.4f}, reviewer={s_reviewer:.4f}")
        assert 0.0 <= s_coder <= 1.0 and 0.0 <= s_reviewer <= 1.0
        assert s_coder > s_reviewer  # coding task semantically closer to Coder profile

        # Verify Redis emb:cache keys were populated (7-day TTL)
        keys = await r.keys("emb:cache:*")
        assert len(keys) >= 1
    finally:
        await r.aclose()
