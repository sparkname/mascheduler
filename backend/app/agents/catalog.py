"""Canonical 5-role pool configuration (§6.1).

Core tags stay orthogonal across roles; aux tags allow controlled cross-role fallback
(e.g. Tester can cover simple Python coding nodes via aux tags at 0.7x Cap).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RoleSpec:
    role: str
    core_tags: list[str]
    aux_tags: list[str]
    instance_count: int
    max_slots: int
    summary: str

    @property
    def prefix(self) -> str:
        return self.role

    def instance_ids(self) -> list[str]:
        return [f"{self.role}-{i + 1}" for i in range(self.instance_count)]

    def profile_text(self) -> str:
        return (
            f"{self.role}（{self.summary}）。"
            f"核心能力标签：{', '.join(self.core_tags)}；"
            f"辅助能力标签：{', '.join(self.aux_tags) if self.aux_tags else '无'}。"
        )


ROLE_CATALOG: dict[str, RoleSpec] = {
    "PlannerAgent": RoleSpec(
        role="PlannerAgent",
        core_tags=["planning", "decomposition"],
        aux_tags=["architecture"],
        instance_count=1,
        max_slots=2,
        summary="任务拆解与项目规划师，负责把自然语言需求拆成无环 DAG 子任务并规划模块边界",
    ),
    "DesignerAgent": RoleSpec(
        role="DesignerAgent",
        core_tags=["architecture", "api", "database"],
        aux_tags=[],
        instance_count=1,
        max_slots=2,
        summary="系统设计师，输出接口文档（路径/方法/请求响应字段）、数据库表结构 SQL 与模块边界说明",
    ),
    "CoderAgent": RoleSpec(
        role="CoderAgent",
        core_tags=["python", "coding", "algorithm"],
        aux_tags=["debug", "testing"],
        instance_count=2,
        max_slots=2,
        summary="核心开发工程师，按接口约定编写 Python 源码、算法与数据结构实现及依赖说明",
    ),
    "TesterAgent": RoleSpec(
        role="TesterAgent",
        core_tags=["testing", "debug", "edge-case"],
        aux_tags=["python", "coding"],
        instance_count=1,
        max_slots=2,
        summary="测试与验证工程师，编写边界单元测试、在沙箱运行 pytest 并给出客观验收结论与缺陷定位",
    ),
    "DocReviewerAgent": RoleSpec(
        role="DocReviewerAgent",
        core_tags=["review", "security", "markdown"],
        aux_tags=["python"],
        instance_count=1,
        max_slots=2,
        summary="代码审查与文档员，检查硬编码密钥、SQL 注入等安全规范问题并撰写工程 README 报告",
    ),
}

ALL_CORE_TAGS: list[str] = sorted(
    {t for spec in ROLE_CATALOG.values() for t in spec.core_tags}
)


def normalize_role_name(role: str | None) -> str | None:
    """Normalize 'Coder' / 'coderagent' -> 'CoderAgent' (case-insensitive)."""
    if not role:
        return None
    key = role.strip().lower()
    if key in ("planner", "designer", "coder", "tester", "docreviewer"):
        key = f"{key}agent"
    for name in ROLE_CATALOG:
        if name.lower() == key:
            return name
    return role.strip()


def default_agent_specs() -> list[tuple[str, RoleSpec]]:
    """Return the 6 default instances with their RoleSpec (1P/1D/2C/1T/1DR, each 2 slots)."""
    pairs: list[tuple[str, RoleSpec]] = []
    for spec in ROLE_CATALOG.values():
        for agent_id in spec.instance_ids():
            pairs.append((agent_id, spec))
    return pairs
