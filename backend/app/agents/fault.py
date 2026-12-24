"""Deterministic fault injection for HITL / demo verification (§7 inject_fault).

Stored in Redis hash `fault:inject:{task_id}` (field=node_id, value=mode) so it works
across processes/restarts. Mode `always_fail_tests` applies an AST logic mutation to
generated Python code so the Tester's real sandbox pytest objectively fails.
"""
from __future__ import annotations

import ast
from pathlib import Path

from redis.asyncio import Redis

FAULT_HASH_PREFIX = "fault:inject:"
VALID_MODES = {"always_fail_tests", "off"}


def fault_hash_key(task_id: str) -> str:
    return f"{FAULT_HASH_PREFIX}{task_id}"


async def set_fault(redis: Redis, task_id: str, node_id: str, mode: str) -> None:
    key = fault_hash_key(task_id)
    if mode in ("off", "none", "clear", ""):
        await redis.hdel(key, node_id)
    else:
        await redis.hset(key, node_id, mode)
        await redis.expire(key, 7 * 24 * 3600)


async def get_fault(redis: Redis | None, task_id: str, node_id: str) -> str | None:
    if redis is None:
        return None
    val = await redis.hget(fault_hash_key(task_id), node_id)
    return val.decode() if isinstance(val, bytes) else val


async def clear_fault(redis: Redis | None, task_id: str, node_id: str) -> None:
    if redis is not None:
        await redis.hdel(fault_hash_key(task_id), node_id)


class _LogicMutator(ast.NodeTransformer):
    def __init__(self) -> None:
        self.mutated = False

    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        self.generic_visit(node)
        if not self.mutated and node.ops:
            first = node.ops[0]
            if isinstance(first, ast.Eq):
                node.ops[0] = ast.NotEq()
                self.mutated = True
            elif isinstance(first, ast.NotEq):
                node.ops[0] = ast.Eq()
                self.mutated = True
            elif isinstance(first, ast.Lt):
                node.ops[0] = ast.Gt()
                self.mutated = True
            elif isinstance(first, ast.LtE):
                node.ops[0] = ast.GtE()
                self.mutated = True
        return node

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        if not self.mutated and isinstance(node.op, ast.Add):
            node.op = ast.Sub()
            self.mutated = True
        elif not self.mutated and isinstance(node.op, ast.Sub):
            node.op = ast.Add()
            self.mutated = True
        return node


def inject_logic_fault(files: dict[str, str]) -> tuple[dict[str, str], str]:
    """Mutate Python logic while keeping valid Python syntax; fallback adds assert False."""
    out = dict(files)
    py_paths = [
        p for p in sorted(out)
        if p.endswith(".py") and not Path(p).name.startswith("test_")
    ]
    for p in py_paths:
        src = out[p]
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        mut = _LogicMutator()
        new_tree = mut.visit(tree)
        if mut.mutated:
            ast.fix_missing_locations(new_tree)
            out[p] = ast.unparse(new_tree) + "\n# [FAULT_INJECTED: always_fail_tests]\n"
            return out, f"已在 {p} 注入比较/算术逻辑反转缺陷"

    target = py_paths[0] if py_paths else "solution.py"
    out[target] = out.get(target, "") + "\nassert False, 'FAULT_INJECTED: forced logic failure'\n"
    return out, f"已在 {target} 末尾注入强制断言失败"
