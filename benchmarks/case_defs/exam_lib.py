"""Exam-side static rules and sealed acceptance runner (§9.4).

These strings are written into the isolated staging directory at scoring time and
executed inside the offline Docker sandbox. They never contain test assertion data
beyond acceptance rules and are never exposed to runtime agents.
"""
from __future__ import annotations

import json

STATIC_RULES_PY = r'''"""AST static rule scorer (thesis plan §9.4 line 755)."""
import ast
import re
from pathlib import Path

EXCLUDED_NAMES = {"test_case.py", "checks.py", "_sealed_checks.py", "_exam_runner.py", "_static_rules.py"}
SK_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-]{6,}")
SQL_KEYWORD_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE)\b", re.IGNORECASE)


def _is_project_source(rel: str) -> bool:
    parts = Path(rel).parts
    if any(p in ("__pycache__", ".pytest_cache", ".git") for p in parts):
        return False
    name = parts[-1]
    if name in EXCLUDED_NAMES or name.startswith("_") or name.startswith("test_") or name.endswith("_test.py"):
        return False
    return name.endswith(".py")


def compute_static_rule_score(root):
    root = Path(root)
    files = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root).as_posix()
        if _is_project_source(rel):
            files.append((rel, p))
    if not files:
        return 0.0, [{"rule": "no_python_source", "file": "", "deduct": 1.0}]

    deductions = []
    for rel, p in files:
        text = p.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError:
            deductions.append({"rule": "syntax_error", "file": rel, "deduct": 0.4})
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
                    deductions.append({"rule": "eval_exec", "file": rel, "deduct": 0.2})
                if isinstance(node.func, ast.Attribute) and node.func.attr in ("execute", "executemany") and node.args:
                    a0 = node.args[0]
                    seg = ast.get_source_segment(text, a0) or ""
                    if (isinstance(a0, ast.BinOp) and isinstance(a0.op, ast.Add)) or (
                        isinstance(a0, ast.JoinedStr) and SQL_KEYWORD_RE.search(seg)
                    ):
                        deductions.append({"rule": "sql_concat_execute", "file": rel, "deduct": 0.2})
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if SK_PATTERN.search(node.value):
                    deductions.append({"rule": "hardcoded_sk_key", "file": rel, "deduct": 0.2})
            if isinstance(node, ast.keyword) and node.arg == "password":
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) and node.value.value:
                    deductions.append({"rule": "hardcoded_password_kw", "file": rel, "deduct": 0.2})
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    deductions.append({"rule": "bare_except_pass", "file": rel, "deduct": 0.1})
    score = max(0.0, round(1.0 - sum(d["deduct"] for d in deductions), 4))
    return score, deductions
'''


CHECKS_PRELUDE = r'''"""Sealed non-pytest acceptance checks (§9.4)."""
import ast
import json
import re
from pathlib import Path

ROUTER_METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "api_route"}
SKIP_PREFIXES = ("_", "test")


def _source_py_files(root: Path) -> list[Path]:
    out = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if "__pycache__" in rel.parts or ".pytest_cache" in rel.parts:
            continue
        if rel.name.startswith(SKIP_PREFIXES) or rel.name.endswith("_test.py"):
            continue
        out.append(p)
    return out


def _collect_routes(root: Path) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    router_prefixes: dict[str, str] = {}
    parsed: list[tuple[ast.Module, str]] = []
    for p in _source_py_files(root):
        text = p.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        parsed.append((tree, text))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                f = node.value.func
                if isinstance(f, ast.Name) and f.id == "APIRouter":
                    for kw in node.value.keywords:
                        if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                            for t in node.targets:
                                if isinstance(t, ast.Name):
                                    router_prefixes[t.id] = kw.value.value.rstrip("/")
    for tree, _text in parsed:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    target = dec.func if isinstance(dec, ast.Call) else dec
                    if not isinstance(target, ast.Attribute) or target.attr not in ROUTER_METHODS:
                        continue
                    route_path = ""
                    if isinstance(dec, ast.Call) and dec.args and isinstance(dec.args[0], ast.Constant):
                        route_path = str(dec.args[0].value)
                    owner = target.value.id if isinstance(target.value, ast.Name) else ""
                    prefix = router_prefixes.get(owner, "") if owner != "app" else ""
                    full = (prefix + "/" + route_path.lstrip("/")).rstrip("/") or "/"
                    if route_path in ("", "/") and prefix:
                        full = prefix
                    methods = [target.attr.upper()]
                    if target.attr == "api_route" and isinstance(dec, ast.Call):
                        for kw in dec.keywords:
                            if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                                methods = [str(e.value).upper() for e in kw.value.elts if isinstance(e, ast.Constant)]
                    for m in methods:
                        found.add((m, full))
    return found


def _combine_path(method: str, path: str) -> tuple[str, str]:
    return (method.upper(), path.rstrip("/") or "/")


def run_acceptance(root: Path) -> list[dict]:
    root = Path(root)
    items: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        items.append({"name": name, "passed": bool(ok), "detail": detail[:300]})

    for rule in RULES:
        kind = rule["type"]
        if kind == "entry_file":
            p = root / rule["path"]
            size = p.stat().st_size if p.exists() and p.is_file() else 0
            ok = size >= int(rule.get("min_bytes", 50))
            add(rule.get("name") or f"入口文件 {rule['path']} 存在且非空", ok, f"bytes={size}")
        elif kind == "readme":
            p = root / "README.md"
            text = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
            low = text.lower()
            ok = len(text.strip()) >= int(rule.get("min_chars", 150))
            missing_groups = []
            for grp in rule.get("all_any", []):
                if not any(alt.lower() in low for alt in grp):
                    missing_groups.append(grp[0])
                    ok = False
            for sub in rule.get("must_contain", []):
                if sub.lower() not in low:
                    missing_groups.append(sub)
                    ok = False
            add(rule.get("name") or "README 文档完整性", ok, f"chars={len(text)} missing={missing_groups}")
        elif kind == "openapi_paths":
            routes = _collect_routes(root)
            missing = []
            for method, path in rule["routes"]:
                m, pt = _combine_path(method, path)
                if (m, pt) not in routes and not (pt == "/" and (m, "") in routes):
                    missing.append(f"{m} {pt}")
            add(rule.get("name") or "OpenAPI 声明必需路径", not missing, f"missing={missing}")
        elif kind == "schema_tokens":
            blob = ""
            for p in _source_py_files(root):
                blob += p.read_text(encoding="utf-8", errors="replace") + "\n"
            for p in root.rglob("*.sql"):
                if not p.name.startswith("_"):
                    blob += p.read_text(encoding="utf-8", errors="replace") + "\n"
            low = blob.lower()
            missing = [t for t in rule["tokens"] if t.lower() not in low]
            add(rule.get("name") or "数据表与关键字段定义", not missing, f"missing={missing}")
        elif kind == "regex":
            blob = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in _source_py_files(root))
            matched = bool(re.search(rule["pattern"], blob, re.S | re.I if rule.get("ignore_case", True) else re.S))
            want = bool(rule.get("must", True))
            add(rule.get("name", "源码规则检查"), matched == want, f"matched={matched} want={want}")
    return items
'''


def build_checks_py(rules: list[dict]) -> str:
    payload = json.dumps(rules, ensure_ascii=False, indent=2)
    return f"{CHECKS_PRELUDE}\n\nRULES = json.loads(r'''{payload}''')\n"


EXAM_RUNNER_PY = r'''"""Run sealed pytest and acceptance checks inside offline sandbox."""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

root = Path(os.environ.get("EXAM_ROOT", "/work"))
t0 = time.perf_counter()
report_file = root / "_pytest_report.json"
try:
    proc = subprocess.run(
        [
            sys.executable, "-m", "pytest", "test_case.py",
            "--json-report", f"--json-report-file={report_file}",
            "-q", "-p", "no:cacheprovider",
        ],
        cwd=str(root), capture_output=True, text=True, timeout=80,
    )
    out_tail = (proc.stdout or "")[-2500:]
    err_tail = (proc.stderr or "")[-1500:]
    rc = proc.returncode
except subprocess.TimeoutExpired as exc:
    out_tail = str(exc)[:1000]
    err_tail = "pytest timed out after 80s"
    rc = -9

rep = json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else {}
summary = rep.get("summary") or {}
total = int(summary.get("total") or 0)
passed = int(summary.get("passed") or 0)
failed = int(summary.get("failed") or 0)
errors = int(summary.get("error") or 0)
exitcode = int(rep.get("exitcode", rc))
collection_error = (exitcode == 2) or (total == 0 and rc != 0) or report_file.exists() is False and rc != 0
pytest_pass_rate = 0.0 if (collection_error or total <= 0) else round(passed / total, 4)

def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(root / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

items = []
try:
    items = _load("_sealed_checks", "_sealed_checks.py").run_acceptance(root)
except Exception as exc:
    items = [{"name": "acceptance_runner_exception", "passed": False, "detail": f"{type(exc).__name__}: {exc}"}]
acc_total = len(items)
acc_passed = sum(1 for x in items if x.get("passed"))
acc_rate = round(acc_passed / acc_total, 4) if acc_total else 0.0

try:
    static_score, deductions = _load("_static_rules", "_static_rules.py").compute_static_rule_score(root)
except Exception as exc:
    static_score, deductions = 0.0, [{"rule": "static_runner_exception", "detail": str(exc), "deduct": 1.0}]

case_score = round(0.5 * pytest_pass_rate + 0.3 * acc_rate + 0.2 * static_score, 4)
success = bool(case_score >= 0.85 and pytest_pass_rate > 0)
result = {
    "pytest_pass_rate": pytest_pass_rate,
    "pytest_passed": passed,
    "pytest_failed": failed,
    "pytest_errors": errors,
    "pytest_total": total,
    "pytest_exit_code": exitcode,
    "pytest_collection_error": bool(collection_error),
    "acceptance_pass_rate": acc_rate,
    "acceptance_passed": acc_passed,
    "acceptance_total": acc_total,
    "acceptance_items": items,
    "static_rule_score": round(float(static_score), 4),
    "static_deductions": deductions,
    "case_score": case_score,
    "success": success,
    "score_threshold": 0.85,
    "score_mode": "sealed_case_score_v1",
    "exam_duration_sec": round(time.perf_counter() - t0, 3),
    "stdout_tail": out_tail[-1500:],
    "stderr_tail": err_tail[-1000:],
}
(root / "_exam_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
'''
