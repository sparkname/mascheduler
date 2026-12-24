"""Generate on-disk sealed benchmark case directories (case.yaml, test_case.py, checks.py, reference/).

Usage:
    python benchmarks/generate_cases.py

Reference solutions under reference/ are ONLY used by selfcheck_cases.py to prove
every sealed test and acceptance rule is solvable and consistent. They are never
exposed to runtime agents.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

from case_defs.easy import EASY_CASES  # noqa: E402
from case_defs.exam_lib import build_checks_py  # noqa: E402
from case_defs.hard import HARD_CASES  # noqa: E402
from case_defs.medium import MEDIUM_CASES  # noqa: E402

LEVEL_LABELS = {"easy": "简单", "medium": "中等", "hard": "复杂"}


def all_specs() -> list[dict]:
    specs = EASY_CASES + MEDIUM_CASES + HARD_CASES
    assert len(specs) == 30
    return specs


def generate(out_root: Path | None = None) -> list[Path]:
    root = out_root or (BENCH_DIR / "cases")
    written = []
    for spec in all_specs():
        cid = spec["id"]
        level = spec["level"]
        kind = spec["kind"]
        expected_file = "app/main.py" if kind == "fastapi" else "solution.py"
        cdir = root / cid
        cdir.mkdir(parents=True, exist_ok=True)

        case_yaml = {
            "id": cid,
            "case_id": cid,
            "title": spec["title"],
            "level": level,
            "level_label": LEVEL_LABELS[level],
            "kind": kind,
            "requirement": spec["requirement"],
            "preferred_role_hints": spec["preferred_role_hints"],
            "expected_file": expected_file,
            "expected_signature": f"{expected_file}" + (" -> app: FastAPI" if kind == "fastapi" else ""),
            "contract_prompt": spec["contract"],
            "score_threshold": 0.85,
            "score_weights": {"pytest": 0.5, "acceptance": 0.3, "static": 0.2},
            "success_rule": "CaseScore >= 0.85 and PytestPassRate > 0",
            "test_focus": "密封 pytest（test_case.py）+ 非 pytest 验收点（checks.py）+ AST 静态规则",
            "acceptance_rules": spec["acceptance"],
        }
        (cdir / "case.yaml").write_text(
            yaml.safe_dump(case_yaml, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        (cdir / "test_case.py").write_text(spec["test_code"] + "\n", encoding="utf-8")
        (cdir / "checks.py").write_text(build_checks_py(spec["acceptance"]), encoding="utf-8")

        for rel, content in spec["reference"].items():
            p = cdir / "reference" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content + ("\n" if content and not content.endswith("\n") else ""), encoding="utf-8")
        written.append(cdir)
    return written


if __name__ == "__main__":
    dirs = generate()
    print(f"Generated {len(dirs)} case directories under {dirs[0].parent}")
