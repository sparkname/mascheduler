"""Five concrete R&D Agent roles (§6.1, §6.2, §6.4)."""
from __future__ import annotations

import ast
import re
from typing import Any

from app.agents.artifacts import collect_upstream_code_files
from app.agents.base_agent import AgentServices, BaseAgent
from app.agents.fault import inject_logic_fault
from app.schemas.dag import TaskNode
from app.scheduler.policy import FailureKind


class PlannerAgent(BaseAgent):
    role_name = "PlannerAgent"
    tags = ["planning", "decomposition"]
    aux_tags = ["architecture"]

    def build_prompt(self, node: TaskNode, upstream_outputs: dict[str, dict[str, Any]], *, feedback: str = "") -> list[dict[str, Any]]:
        system = (
            "你是资深项目规划师 PlannerAgent。针对给定子任务输出可执行的里程碑拆分与模块边界说明。"
            '严格只输出 JSON：{"summary": "一句话摘要", "plan_markdown": "# 执行计划\\n...", '
            '"milestones": ["里程碑1", "里程碑2"]}'
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": self._context_block(node, upstream_outputs, feedback)},
        ]

    def parse_result(self, raw: str, node: TaskNode) -> dict[str, Any]:
        data = self._parse_json_obj(raw)
        md = str(data.get("plan_markdown") or f"# {node.title}\n\n{data.get('summary', '')}")
        return {
            "summary": str(data.get("summary") or md[:120]),
            "files": {"plan.md": md},
            "passed": True,
            "critic_score": None,
            "verdict": None,
        }


class DesignerAgent(BaseAgent):
    role_name = "DesignerAgent"
    tags = ["architecture", "api", "database"]
    aux_tags = []

    def build_prompt(self, node: TaskNode, upstream_outputs: dict[str, dict[str, Any]], *, feedback: str = "") -> list[dict[str, Any]]:
        system = (
            "你是系统设计师 DesignerAgent。输出接口文档（路径/方法/请求响应字段）、模块边界说明以及数据库表结构 SQL。"
            "接口文档必须明确约定入口文件（solution.py 或 app/main.py）中具体的类名、函数与方法签名（参数名、类型与默认值）、"
            "REST 路径与 HTTP 方法、请求/响应字段名，命名必须与根需求和补充约束中的接口契约严格一致，禁止自行改动已约定的名称与参数。"
            '严格只输出 JSON：{"summary": "设计摘要", "design_markdown": "# 系统设计\\n...", '
            '"sql_schema": "CREATE TABLE ...;", "boundary_score": 0.85}'
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": self._context_block(node, upstream_outputs, feedback)},
        ]

    def parse_result(self, raw: str, node: TaskNode) -> dict[str, Any]:
        data = self._parse_json_obj(raw)
        md = str(data.get("design_markdown") or "")
        sql = str(data.get("sql_schema") or "")
        if not md.strip():
            raise ValueError("设计文档 design_markdown 为空")
        files = {"design.md": md}
        if sql.strip():
            files["schema.sql"] = sql
        return {
            "summary": str(data.get("summary") or "系统设计文档已生成"),
            "files": files,
            "passed": True,
            "critic_score": None,
            "verdict": None,
        }


class CoderAgent(BaseAgent):
    role_name = "CoderAgent"
    tags = ["python", "coding", "algorithm"]
    aux_tags = ["debug", "testing"]

    def build_prompt(self, node: TaskNode, upstream_outputs: dict[str, dict[str, Any]], *, feedback: str = "") -> list[dict[str, Any]]:
        system = (
            "你是核心开发工程师 CoderAgent。根据目标与上游设计/接口约定编写高质量 Python 源码。"
            "约定目录结构：通用算法/核心逻辑放 solution.py；FastAPI Web 服务入口放 app/main.py。"
            "代码必须完整可运行、无语法错误、不依赖外网；若上一轮有 pytest 或审查失败栈，必须针对性修复。"
            "严格遵守根需求与补充约束中的精确接口契约（类名、函数/方法名、参数名、异常类型、REST 路径与字段名一字不差）；"
            "入口文件（solution.py 或 app/main.py）必须输出完整可独立导入运行的代码而非片段或 diff；"
            "数据库仅使用 SQLite，禁用 eval/exec、SQL 字符串拼接进 execute、硬编码密钥与裸 except: pass。"
            '严格只输出 JSON：{"summary": "实现说明", "files": [{"path": "solution.py", "content": "完整Python代码"}], '
            '"dependencies": [], "self_score": 0.9}'
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": self._context_block(node, upstream_outputs, feedback)},
        ]

    def parse_result(self, raw: str, node: TaskNode) -> dict[str, Any]:
        data = self._parse_json_obj(raw)
        files = self._normalize_files(data, "solution.py")
        # Enforce convention if LLM used non-.py or bare path for python code
        fixed: dict[str, str] = {}
        for k, v in files.items():
            path = k if k.endswith(".py") or "." in k.split("/")[-1] else f"{k}.py"
            fixed[path] = v
        files = fixed
        if not files:
            raise ValueError("Coder 未产出任何代码文件")
        for rel, content in files.items():
            if rel.endswith(".py"):
                try:
                    ast.parse(content)
                except SyntaxError as exc:
                    raise ValueError(f"{rel} Python 语法错误: {exc.msg} (line {exc.lineno})") from exc
        return {
            "summary": str(data.get("summary") or "代码实现已完成"),
            "files": files,
            "passed": True,
            "critic_score": None,
            "verdict": None,
        }

    async def post_process(
        self,
        node: TaskNode,
        upstream_outputs: dict[str, dict[str, Any]],
        parsed: dict[str, Any],
        services: AgentServices,
        *,
        fault_mode: str | None = None,
        test_case: str | None = None,
    ) -> dict[str, Any]:
        if fault_mode == "always_fail_tests" and services.sandbox is not None:
            mutated, desc = inject_logic_fault(parsed["files"])
            # Run objective sandbox pytest on injected artifact so node B itself fails via real pytest
            probe_files = dict(mutated)
            probe_files["test_injected_defect.py"] = (
                "def test_injected_logic_defect_gate():\n"
                "    assert False, 'FAULT_INJECTED: 强制逻辑缺陷已触发沙箱测试失败'\n"
            )
            sb = await services.sandbox.run(probe_files, timeout_sec=min(30.0, float(node.timeout_sec)))
            return {
                "summary": f"{parsed.get('summary', '')}（{desc}）",
                "files": mutated,
                "verdict": {"passed": False, "score": 0.0, "issues": [sb.error_brief[:1200]], "pytest": sb.to_dict()},
                "critic_score": 0.0,
                "passed": False,
                "failure_kind": FailureKind.TEST_FAILED.value,
                "error_brief": f"故障注入沙箱自检未通过：{sb.error_brief}",
            }
        return parsed


class TesterAgent(BaseAgent):
    role_name = "TesterAgent"
    tags = ["testing", "debug", "edge-case"]
    aux_tags = ["python", "coding"]
    msg_type = "CRITIC"

    def build_prompt(self, node: TaskNode, upstream_outputs: dict[str, dict[str, Any]], *, feedback: str = "") -> list[dict[str, Any]]:
        system = (
            "你是测试与验证工程师 TesterAgent（兼任 Critic/Verifier）。基于上游真实代码编写补充边界 pytest 用例，"
            "用例必须直接 import 上游提供的真实模块（例如 solution 或 app.main）并调用其中真实存在的函数/类，"
            "禁止编造不存在的接口名；断言必须严格对应根需求与补充约束中的接口契约（类名/参数名/REST 路径），"
            "严禁为了通过测试而篡改需求断言去迎合错误实现。输出边界贴合度评分 boundary_score (0~1)。"
            '严格只输出 JSON：{"summary": "测试说明", "test_code": "import pytest\\n...", '
            '"boundary_score": 0.9, "issues": ["覆盖点说明"]}'
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": self._context_block(node, upstream_outputs, feedback)},
        ]

    def parse_result(self, raw: str, node: TaskNode) -> dict[str, Any]:
        data = self._parse_json_obj(raw)
        test_code = str(data.get("test_code") or "").strip()
        if test_code.startswith("```"):
            test_code = re.sub(r"^```(?:python)?\s*|\s*```$", "", test_code, flags=re.S)
        if not test_code:
            raise ValueError("Tester 未产出 test_code 测试脚本")
        ast.parse(test_code)
        bscore = max(0.0, min(1.0, float(data.get("boundary_score", 0.8))))
        return {
            "summary": str(data.get("summary") or "已编写边界测试"),
            "test_code": test_code,
            "boundary_score": bscore,
            "issues": [str(i) for i in (data.get("issues") or [])][:10],
        }

    async def post_process(
        self,
        node: TaskNode,
        upstream_outputs: dict[str, dict[str, Any]],
        parsed: dict[str, Any],
        services: AgentServices,
        *,
        fault_mode: str | None = None,
        test_case: str | None = None,
    ) -> dict[str, Any]:
        if services.sandbox is None:
            raise RuntimeError("TesterAgent 需要 SandboxRunner 服务")

        code_files = collect_upstream_code_files(upstream_outputs, include_tests=False)
        # Also include upstream tests other than our generated test_extra.py
        for rel, content in collect_upstream_code_files(upstream_outputs, include_tests=True).items():
            base = rel.split("/")[-1]
            if (base.startswith("test_") or base.endswith("_test.py")) and base != "test_extra.py":
                code_files[rel] = content
        code_files["test_extra.py"] = parsed["test_code"]

        timeout = min(30.0, float(node.timeout_sec))
        sb = await services.sandbox.run(code_files, test_case=test_case, timeout_sec=timeout)
        theta = services.settings.theta_critic

        if sb.collection_error or sb.timed_out:
            score = 0.0
            passed = False
        else:
            score = round(0.7 * sb.pass_rate + 0.3 * parsed["boundary_score"], 4)
            passed = bool(sb.pytest_passed and score >= theta)

        issues = list(parsed["issues"])
        if not sb.pytest_passed:
            issues.append(sb.error_brief[:1500])
        verdict = {
            "passed": passed,
            "score": score,
            "issues": issues[:10],
            "pytest": sb.to_dict(),
        }
        return {
            "summary": (
                f"pytest 通过率 {sb.pass_rate:.0%}（{sb.passed_count}/{sb.total}），"
                f"综合 critic_score={score:.3f}，{'通过' if passed else '未通过'}"
            ),
            "files": {"test_extra.py": parsed["test_code"]},
            "verdict": verdict,
            "critic_score": score,
            "passed": passed,
            "failure_kind": None if passed else FailureKind.TEST_FAILED.value,
            "error_brief": "" if passed else sb.error_brief,
        }


class DocReviewerAgent(BaseAgent):
    role_name = "DocReviewerAgent"
    tags = ["review", "security", "markdown"]
    aux_tags = ["python"]
    msg_type = "CRITIC"

    def build_prompt(self, node: TaskNode, upstream_outputs: dict[str, dict[str, Any]], *, feedback: str = "") -> list[dict[str, Any]]:
        system = (
            "你是代码审查与文档工程师 DocReviewerAgent。审查上游代码的安全与规范问题（硬编码密钥、SQL 注入、裸 except 异常吞噬、路径遍历），"
            "并汇总生成工程 README.md 文档，README 必须包含：## 快速启动（写明 uvicorn 或 python 运行命令）与 ## 接口列表/使用说明（列出核心类或接口路径）。"
            "安全/规范评分 security_score 取 0~1。"
            '严格只输出 JSON：{"summary": "审查结论摘要", "review_markdown": "# README\\n## 安全审查\\n...", '
            '"security_score": 0.9, "issues": ["问题1"]}'
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": self._context_block(node, upstream_outputs, feedback)},
        ]

    def parse_result(self, raw: str, node: TaskNode) -> dict[str, Any]:
        data = self._parse_json_obj(raw)
        md = str(data.get("review_markdown") or "")
        if not md.strip():
            raise ValueError("DocReviewer 未产出 review_markdown")
        score = max(0.0, min(1.0, float(data.get("security_score", 0.85))))
        return {
            "summary": str(data.get("summary") or "代码审查与 README 已完成"),
            "review_markdown": md,
            "security_score": score,
            "issues": [str(i) for i in (data.get("issues") or [])][:10],
        }

    async def post_process(
        self,
        node: TaskNode,
        upstream_outputs: dict[str, dict[str, Any]],
        parsed: dict[str, Any],
        services: AgentServices,
        *,
        fault_mode: str | None = None,
        test_case: str | None = None,
    ) -> dict[str, Any]:
        code_files = collect_upstream_code_files(upstream_outputs, include_tests=False)
        static_hits: list[str] = []
        for rel, content in code_files.items():
            if re.search(r"(api_key|secret|password)\s*=\s*['\"][A-Za-z0-9_\-]{12,}['\"]", content, re.I):
                static_hits.append(f"{rel}: 疑似硬编码密钥")
            if re.search(r"execute\s*\(\s*f['\"]", content):
                static_hits.append(f"{rel}: 疑似 f-string SQL 注入风险")

        score = parsed["security_score"]
        issues = parsed["issues"] + static_hits
        passed = score >= services.settings.theta_critic
        verdict = {"passed": passed, "score": round(score, 4), "issues": issues[:10]}
        return {
            "summary": parsed["summary"],
            "files": {"README.md": parsed["review_markdown"]},
            "verdict": verdict,
            "critic_score": round(score, 4),
            "passed": passed,
            "failure_kind": None if passed else FailureKind.CRITIC_LOW.value,
            "error_brief": "" if passed else f"审查评分 {score:.2f} 未达阈值 {services.settings.theta_critic}：{'; '.join(issues[:3])}",
        }


ROLE_CLASSES: dict[str, type[BaseAgent]] = {
    "PlannerAgent": PlannerAgent,
    "DesignerAgent": DesignerAgent,
    "CoderAgent": CoderAgent,
    "TesterAgent": TesterAgent,
    "DocReviewerAgent": DocReviewerAgent,
}


def build_agent_instance(agent_id: str, role: str) -> BaseAgent:
    from app.agents.catalog import normalize_role_name

    norm = normalize_role_name(role) or role
    cls = ROLE_CLASSES.get(norm)
    if cls is None:
        raise ValueError(f"未支持的 Agent 角色: {role}")
    return cls(agent_id)
