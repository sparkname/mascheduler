"""init 5 core tables

Revision ID: 0001_init
Revises:
Create Date: 2026-12-24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_init"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("requirement", sa.Text(), nullable=False),
        sa.Column("policy", sa.String(length=32), nullable=False, server_default="Ours"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("total_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_yuan", sa.Float(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("config_snapshot", sa.JSON(), nullable=True),
    )

    op.create_table(
        "task_nodes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=False),
        sa.Column("definition_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("assigned_agent_id", sa.String(length=64), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("context_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("output_json", sa.JSON(), nullable=True),
        sa.Column("snapshot_json", sa.JSON(), nullable=True),
        sa.Column("hitl_reason", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("job_id", "node_id", name="uq_task_nodes_job_node"),
    )
    op.create_index("ix_task_nodes_job_id", "task_nodes", ["job_id"])

    op.create_table(
        "execution_logs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.String(length=64), nullable=True),
        sa.Column("node_id", sa.String(length=128), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("agent_id", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False, server_default="LLM_CALL"),
        sa.Column("prompt_text", sa.Text(), nullable=False),
        sa.Column("response_text", sa.Text(), nullable=False),
        sa.Column("verdict_json", sa.JSON(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_yuan", sa.Float(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("envelope_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_execution_logs_job_id", "execution_logs", ["job_id"])

    op.create_table(
        "agent_reputation",
        sa.Column("agent_id", sa.String(length=64), primary_key=True),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("reputation", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("ewma_score", sa.Float(), nullable=False, server_default="0.8"),
        sa.Column("success_cnt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fail_cnt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "benchmark_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("policy", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=16), nullable=False),
        sa.Column("repeat_idx", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("case_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("first_pass_rate", sa.Float(), nullable=False, server_default="0"),
        sa.Column("makespan_sec", sa.Float(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_yuan", sa.Float(), nullable=False, server_default="0"),
        sa.Column("jain_index", sa.Float(), nullable=False, server_default="0"),
        sa.Column("metrics_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "batch_id", "policy", "case_id", "repeat_idx",
            name="uq_benchmark_run_combo",
        ),
    )
    op.create_index("ix_benchmark_runs_batch_id", "benchmark_runs", ["batch_id"])


def downgrade() -> None:
    op.drop_index("ix_benchmark_runs_batch_id", table_name="benchmark_runs")
    op.drop_table("benchmark_runs")
    op.drop_table("agent_reputation")
    op.drop_index("ix_execution_logs_job_id", table_name="execution_logs")
    op.drop_table("execution_logs")
    op.drop_index("ix_task_nodes_job_id", table_name="task_nodes")
    op.drop_table("task_nodes")
    op.drop_table("jobs")
