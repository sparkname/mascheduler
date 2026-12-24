"""Self-implemented graph algorithms (§4.1, §3.3).

- Kahn topological sort (FIFO over original node declaration order for determinism)
- Layered depth: roots depth=0, others 1 + max(upstream depth)
- Cycle detection returning un-emitted nodes and suspected cycle edges (for LLM feedback)
- Forward BFS downstream reachable closure (for resume rerun scope & batch skip)
- Ready-node predicate & Job status aggregation (§3.3 state machine rules)
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Iterable

import networkx as nx

from app.core.exceptions import CycleDetectedError
from app.schemas.dag import DagSpec, JobStatus, NodeStatus, TaskNode


@dataclass
class TopoResult:
    order: list[str]
    depth: dict[str, int]
    layers: list[list[str]]
    edges: list[tuple[str, str]] = field(default_factory=list)  # (upstream, downstream)


def _coerce_nodes(dag_or_nodes: DagSpec | Iterable[TaskNode]) -> list[TaskNode]:
    return dag_or_nodes.nodes if isinstance(dag_or_nodes, DagSpec) else list(dag_or_nodes)


def _validate_edges(nodes: list[TaskNode]) -> dict[str, TaskNode]:
    node_map: dict[str, TaskNode] = {}
    for n in nodes:
        if n.node_id in node_map:
            raise ValueError(f"存在重复的 node_id: {n.node_id}")
        node_map[n.node_id] = n
    id_set = set(node_map)
    for n in nodes:
        for dep in n.depends_on:
            if dep not in id_set:
                raise ValueError(f"节点 {n.node_id} 依赖了不存在的节点 {dep}")
            if dep == n.node_id:
                raise ValueError(f"节点 {n.node_id} 自依赖")
    return node_map


def analyze_dag(dag_or_nodes: DagSpec | Iterable[TaskNode]) -> TopoResult:
    """Run Kahn's algorithm; raise CycleDetectedError on cycles (cross-checked with networkx).

    Pure-Python implementation is the primary path (答辩可讲透细节)；networkx 仅作独立校验。
    """
    nodes = _coerce_nodes(dag_or_nodes)
    node_map = _validate_edges(nodes)

    indegree: dict[str, int] = {n.node_id: len(n.depends_on) for n in nodes}
    outgoing: dict[str, list[str]] = {n.node_id: [] for n in nodes}
    for n in nodes:
        for dep in n.depends_on:
            outgoing[dep].append(n.node_id)

    # queue keeps original declaration order among currently-zero-indegree nodes
    queue: deque[str] = deque(n.node_id for n in nodes if indegree[n.node_id] == 0)
    order: list[str] = []
    depth: dict[str, int] = {}
    layers: list[list[str]] = []
    layer_of: dict[str, int] = {}

    while queue:
        layer_size = len(queue)
        current_layer: list[str] = []
        for _ in range(layer_size):
            nid = queue.popleft()
            n = node_map[nid]
            order.append(nid)
            current_layer.append(nid)
            d = 0 if not n.depends_on else 1 + max(depth[dep] for dep in n.depends_on)
            depth[nid] = d
            layer_of[nid] = d
            for nxt in outgoing[nid]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
        layers.append(current_layer)

    if len(order) != len(nodes):
        remaining = [n.node_id for n in nodes if indegree[n.node_id] > 0]
        remaining_set = set(remaining)
        # All edges inside the un-emitted subgraph (for context)
        remaining_edges = [
            (dep, n.node_id)
            for n in nodes
            if n.node_id in remaining_set
            for dep in n.depends_on
            if dep in remaining_set
        ]
        # Precise cycle-closing edges extracted via DFS back-edges on remaining subgraph
        cycle_edges = _extract_cycle_edges(node_map, remaining_set)
        raise CycleDetectedError(
            f"DAG 存在环路，涉及未弹出节点 {remaining}，闭环依赖边 {cycle_edges}，"
            f"未弹出子图内部依赖 {remaining_edges}",
            remaining_nodes=remaining,
            cycle_edges=cycle_edges,
        )

    result = TopoResult(
        order=order,
        depth=depth,
        layers=layers,
        edges=[(dep, n.node_id) for n in nodes for dep in n.depends_on],
    )
    _crosscheck_networkx(nodes, result)
    return result


def _crosscheck_networkx(nodes: list[TaskNode], result: TopoResult) -> None:
    """Independent cross-check via networkx (§1.4: 核心自己写，networkx 辅助校验)."""
    g = nx.DiGraph()
    for n in nodes:
        g.add_node(n.node_id)
        for dep in n.depends_on:
            g.add_edge(dep, n.node_id)
    assert nx.is_directed_acyclic_graph(g), "networkx cross-check disagrees on acyclicity"
    assert len(list(nx.topological_sort(g))) == len(result.order)


def _extract_cycle_edges(
    node_map: dict[str, TaskNode], remaining_set: set[str]
) -> list[tuple[str, str]]:
    """Return edges lying inside non-trivial SCCs (size >= 2 or self-loop).

    A node belongs to a cycle iff its strongly connected component has >=2 members
    (or a self-loop). Downstream victims of a cycle form singleton SCCs and are excluded.
    Edges are returned in graph direction (upstream dependency -> downstream dependent).
    """
    outgoing: dict[str, list[str]] = {nid: [] for nid in remaining_set}
    for nid in remaining_set:
        for dep in node_map[nid].depends_on:
            if dep in remaining_set:
                outgoing[dep].append(nid)

    # Iterative Kosaraju: pass 1 finishing times on G, pass 2 on reverse G
    visited: set[str] = set()
    finish_order: list[str] = []
    for start in sorted(remaining_set):
        if start in visited:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        visited.add(start)
        while stack:
            node, idx = stack[-1]
            nbrs = outgoing[node]
            if idx < len(nbrs):
                stack[-1] = (node, idx + 1)
                nxt = nbrs[idx]
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append((nxt, 0))
            else:
                finish_order.append(node)
                stack.pop()

    rev_out: dict[str, list[str]] = {nid: [] for nid in remaining_set}
    for u, v_list in outgoing.items():
        for v in v_list:
            rev_out[v].append(u)

    assigned: set[str] = set()
    cycle_nodes_in_sccs: set[str] = set()
    for start in reversed(finish_order):
        if start in assigned:
            continue
        comp: list[str] = []
        stack2 = [start]
        assigned.add(start)
        while stack2:
            cur = stack2.pop()
            comp.append(cur)
            for nxt in rev_out[cur]:
                if nxt not in assigned:
                    assigned.add(nxt)
                    stack2.append(nxt)
        if len(comp) >= 2 or start in node_map[start].depends_on:
            cycle_nodes_in_sccs.update(comp)

    return [
        (dep, nid)
        for nid in sorted(cycle_nodes_in_sccs)
        for dep in node_map[nid].depends_on
        if dep in cycle_nodes_in_sccs
    ]


def downstream_closure(
    dag_or_nodes: DagSpec | Iterable[TaskNode],
    node_id: str,
    *,
    include_self: bool = False,
) -> set[str]:
    """Forward BFS over outgoing edges to find all transitive downstream nodes."""
    nodes = _coerce_nodes(dag_or_nodes)
    node_map = _validate_edges(nodes)
    if node_id not in node_map:
        raise KeyError(f"节点不存在: {node_id}")

    outgoing: dict[str, list[str]] = {nid: [] for nid in node_map}
    for n in nodes:
        for dep in n.depends_on:
            outgoing[dep].append(n.node_id)

    visited: set[str] = {node_id} if include_self else set()
    queue: deque[str] = deque([node_id])
    while queue:
        cur = queue.popleft()
        for nxt in outgoing[cur]:
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def upstream_closure(
    dag_or_nodes: DagSpec | Iterable[TaskNode],
    node_id: str,
) -> set[str]:
    nodes = _coerce_nodes(dag_or_nodes)
    node_map = _validate_edges(nodes)
    if node_id not in node_map:
        raise KeyError(f"节点不存在: {node_id}")
    visited: set[str] = set()
    queue: deque[str] = deque(node_map[node_id].depends_on)
    while queue:
        cur = queue.popleft()
        if cur not in visited:
            visited.add(cur)
            queue.extend(node_map[cur].depends_on)
    return visited


def is_ready(node: TaskNode, status_by_id: dict[str, NodeStatus]) -> bool:
    """§3.3 rule 1: PENDING -> READY iff ALL depends_on are SUCCESS or SKIPPED."""
    if node.status not in (NodeStatus.PENDING, NodeStatus.READY):
        return False
    return all(
        status_by_id.get(dep) in (NodeStatus.SUCCESS, NodeStatus.SKIPPED)
        for dep in node.depends_on
    )


def is_blocked_by_hitl(node: TaskNode, status_by_id: dict[str, NodeStatus]) -> bool:
    """Node itself is not in WAITING_HUMAN, but at least one upstream is (§3.3 rule 2)."""
    if node.status in (NodeStatus.WAITING_HUMAN, NodeStatus.SUCCESS, NodeStatus.FAILED):
        return False
    return any(status_by_id.get(dep) == NodeStatus.WAITING_HUMAN for dep in node.depends_on)


def aggregate_job_status(statuses: Iterable[NodeStatus]) -> JobStatus:
    """§3.3 rule 3: aggregate node statuses into top-level Job status."""
    sts = list(statuses)
    if not sts:
        return JobStatus.PENDING
    if any(s == NodeStatus.WAITING_HUMAN for s in sts):
        # Active running nodes take precedence while something is still executing;
        # once no RUNNING/READY remains, surface WAITING_HUMAN.
        if any(s in (NodeStatus.RUNNING, NodeStatus.READY) for s in sts):
            return JobStatus.RUNNING
        return JobStatus.WAITING_HUMAN
    if all(s == NodeStatus.SUCCESS for s in sts):
        return JobStatus.SUCCESS
    if any(s == NodeStatus.FAILED for s in sts):
        return JobStatus.FAILED
    if any(s == NodeStatus.PENDING for s in sts):
        return JobStatus.PENDING
    # Remaining mix of SUCCESS and SKIPPED without FAILED
    return JobStatus.PARTIAL_SUCCESS
