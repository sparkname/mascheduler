"""Tests for self-implemented Kahn topo, depth, cycle feedback, BFS closure, state machine."""
from __future__ import annotations

import pytest

from app.core.exceptions import CycleDetectedError
from app.scheduler.topology import (
    aggregate_job_status,
    analyze_dag,
    downstream_closure,
    is_blocked_by_hitl,
    is_ready,
    upstream_closure,
)
from app.schemas.dag import DagSpec, JobStatus, NodeStatus, TaskNode


def make_node(nid: str, deps: list[str] | None = None) -> TaskNode:
    return TaskNode(
        node_id=nid,
        title=f"T-{nid}",
        goal_description=f"goal of {nid}",
        depends_on=deps or [],
    )


def test_kahn_normal_diamond_order_depth_and_layers():
    # 7-node two-branch DAG:
    # root -> design -> [code_a, code_b] -> test_a (after code_a), test_all (after code_a, code_b)
    # doc depends on test_all
    nodes = [
        make_node("n_plan", []),
        make_node("n_design", ["n_plan"]),
        make_node("n_code_a", ["n_design"]),
        make_node("n_code_b", ["n_design"]),
        make_node("n_test_a", ["n_code_a"]),
        make_node("n_test_all", ["n_code_a", "n_code_b"]),
        make_node("n_doc", ["n_test_a", "n_test_all"]),
    ]
    dag = DagSpec(root_goal="demo", nodes=nodes)
    res = analyze_dag(dag)

    assert len(res.order) == 7
    pos = {nid: i for i, nid in enumerate(res.order)}
    for n in nodes:
        for dep in n.depends_on:
            assert pos[dep] < pos[n.node_id]

    assert res.depth["n_plan"] == 0
    assert res.depth["n_design"] == 1
    assert res.depth["n_code_a"] == 2
    assert res.depth["n_code_b"] == 2
    assert res.depth["n_test_a"] == 3
    assert res.depth["n_test_all"] == 3  # max(depth(code_a)=2, depth(code_b)=2) + 1
    assert res.depth["n_doc"] == 4       # max(3, 3) + 1

    assert res.layers[0] == ["n_plan"]
    assert set(res.layers[2]) == {"n_code_a", "n_code_b"}


def test_kahn_cycle_raises_with_remaining_nodes_and_edges():
    nodes = [
        make_node("independent_ok", []),       # acyclic root (should emit fine)
        make_node("downstream_of_cycle", ["a"]), # depends on cycle, stuck in queue
        make_node("a", ["c"]),
        make_node("b", ["a"]),
        make_node("c", ["b"]),
    ]
    with pytest.raises(CycleDetectedError) as exc_info:
        analyze_dag(nodes)

    err = exc_info.value
    # "independent_ok" emitted; cycle {a,b,c} + downstream_of_cycle remain
    assert set(err.remaining_nodes) == {"a", "b", "c", "downstream_of_cycle"}
    assert set(err.cycle_edges) == {("c", "a"), ("a", "b"), ("b", "c")}


def test_self_dep_and_missing_dep_rejected():
    with pytest.raises(ValueError, match="自依赖"):
        analyze_dag([make_node("x", ["x"])])
    with pytest.raises(ValueError, match="不存在的节点"):
        analyze_dag([make_node("x", ["ghost"])])


def test_forward_bfs_downstream_closure_and_upstream():
    nodes = [
        make_node("root", []),
        make_node("m1", ["root"]),
        make_node("m2", ["root"]),
        make_node("leaf1", ["m1"]),
        make_node("leaf2", ["m2", "leaf1"]),
        make_node("other_branch", []),
    ]
    # downstream of root excludes independent other_branch
    assert downstream_closure(nodes, "root") == {"m1", "m2", "leaf1", "leaf2"}
    assert downstream_closure(nodes, "m1") == {"leaf1", "leaf2"}
    assert downstream_closure(nodes, "m1", include_self=True) == {"m1", "leaf1", "leaf2"}
    assert downstream_closure(nodes, "leaf2") == set()
    assert upstream_closure(nodes, "leaf2") == {"root", "m1", "m2", "leaf1"}
    with pytest.raises(KeyError):
        downstream_closure(nodes, "nonexistent")


def test_state_machine_rules():
    s = {"a": NodeStatus.SUCCESS, "b": NodeStatus.SKIPPED, "c": NodeStatus.PENDING}
    n = TaskNode(
        node_id="x", title="x", goal_description="x", depends_on=["a", "b"]
    )
    assert is_ready(n, s) is True

    s_wait = {"a": NodeStatus.SUCCESS, "b": NodeStatus.WAITING_HUMAN}
    assert is_ready(n, s_wait) is False
    assert is_blocked_by_hitl(n, s_wait) is True  # stays PENDING with flag, no BLOCKED status

    assert aggregate_job_status([NodeStatus.RUNNING, NodeStatus.WAITING_HUMAN]) == JobStatus.RUNNING
    assert aggregate_job_status([NodeStatus.SUCCESS, NodeStatus.WAITING_HUMAN]) == JobStatus.WAITING_HUMAN
    assert aggregate_job_status([NodeStatus.SUCCESS, NodeStatus.SUCCESS]) == JobStatus.SUCCESS
    assert aggregate_job_status([NodeStatus.SUCCESS, NodeStatus.FAILED]) == JobStatus.FAILED
    assert aggregate_job_status([NodeStatus.SUCCESS, NodeStatus.SKIPPED]) == JobStatus.PARTIAL_SUCCESS
