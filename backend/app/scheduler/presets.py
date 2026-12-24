"""Built-in preset DAGs (§7 preset_dag_id).

`hitl_7node`: two parallel branches A->B->D and C->E->F converging to G (7 nodes total).
Used by Step 3 DoD fault-injection / resume verification and by the demo console.
"""
from __future__ import annotations

from app.schemas.dag import DagSpec

PRESET_DAGS: dict[str, dict] = {
    "hitl_7node": {
        "root_goal": "实现一个带单元测试与代码审查的字符串/算法处理模块（HITL 七节点演示预设）",
        "nodes": [
            {
                "node_id": "A",
                "title": "核心模块接口设计",
                "goal_description": "设计 solution.py 的公开接口（包含 clean_text(text: str) -> str 函数，去除首尾空白并压缩内部连续空白为单空格）的函数签名、参数与返回值约定，写入 design.md",
                "required_tags": ["architecture", "api"],
                "preferred_role": "DesignerAgent",
                "depends_on": [],
                "max_retries": 2,
            },
            {
                "node_id": "B",
                "title": "核心算法编码实现",
                "goal_description": "实现 Python 文件 solution.py，提供函数 clean_text(text: str) -> str：去除首尾空白并将内部连续空白字符压缩为单个空格；非字符串输入抛出 TypeError。",
                "required_tags": ["python", "coding"],
                "preferred_role": "CoderAgent",
                "depends_on": ["A"],
                # Fast DoD trigger: 1 business retry then L3 when fault injection is active
                "max_retries": 1,
            },
            {
                "node_id": "C",
                "title": "分支二规划说明",
                "goal_description": "编写分支二（文档与使用说明方向）的执行计划 plan.md，简述 README 使用说明的章节结构。",
                "required_tags": ["planning", "decomposition"],
                "preferred_role": "PlannerAgent",
                "depends_on": [],
                "max_retries": 2,
            },
            {
                "node_id": "D",
                "title": "核心模块沙箱测试验证",
                "goal_description": "针对 solution.py 中的 clean_text 函数编写边界测试（空字符串、全空格、多段连续空白/换行、非字符串输入），运行 pytest 验证正确性并给出 verdict。",
                "required_tags": ["testing", "debug"],
                "preferred_role": "TesterAgent",
                "depends_on": ["B"],
                "max_retries": 1,
            },
            {
                "node_id": "E",
                "title": "使用示例与接口补充说明",
                "goal_description": "补充 clean_text 的典型调用示例与注意事项说明，输出 Markdown 设计补充说明。",
                "required_tags": ["architecture"],
                "preferred_role": "DesignerAgent",
                "depends_on": ["C"],
                "max_retries": 2,
            },
            {
                "node_id": "F",
                "title": "分支二文档安全审查",
                "goal_description": "对分支二设计说明做规范与一致性审查，生成 README 草稿，确保无夸大承诺。",
                "required_tags": ["review", "markdown"],
                "preferred_role": "DocReviewerAgent",
                "depends_on": ["E"],
                "max_retries": 2,
            },
            {
                "node_id": "G",
                "title": "汇总验收报告",
                "goal_description": "汇总 D 的测试结论与 F 的审查结论，输出最终项目执行计划/验收汇总 plan.md。",
                "required_tags": ["planning"],
                "preferred_role": "PlannerAgent",
                "depends_on": ["D", "F"],
                "max_retries": 2,
            },
        ],
    }
}


def get_preset_dag(preset_id: str) -> DagSpec:
    if preset_id not in PRESET_DAGS:
        raise KeyError(f"未知预设 DAG: {preset_id}，可选 {list(PRESET_DAGS.keys())}")
    return DagSpec.model_validate(PRESET_DAGS[preset_id])
