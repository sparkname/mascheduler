"""Sealed non-pytest acceptance checks (§9.4)."""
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


RULES = json.loads(r'''[
  {
    "type": "entry_file",
    "path": "app/main.py",
    "min_bytes": 300
  },
  {
    "type": "openapi_paths",
    "name": "OpenAPI 声明文章与评论路由",
    "routes": [
      [
        "POST",
        "/posts"
      ],
      [
        "POST",
        "/posts/{post_id}/publish"
      ],
      [
        "POST",
        "/posts/{post_id}/comments"
      ],
      [
        "GET",
        "/posts/{post_id}/comments"
      ],
      [
        "DELETE",
        "/comments/{comment_id}"
      ]
    ]
  },
  {
    "type": "schema_tokens",
    "tokens": [
      "posts",
      "comments",
      "comment_count",
      "parent_id"
    ]
  }
]''')
