"""Self-check all 30 sealed cases inside the offline Docker sandbox (Step 5 DoD).

For every case:
  1) Positive check: reference solution must achieve CaseScore == 1.0 and success=True.
  2) Negative control: an empty/wrong stub must NOT be marked successful (proves the
     sealed exam has real discriminating power and is not trivially passing).
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
sys.path.insert(0, str(BENCH_DIR))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from case_defs.easy import EASY_CASES  # noqa: E402
from case_defs.hard import HARD_CASES  # noqa: E402
from case_defs.medium import MEDIUM_CASES  # noqa: E402
from scorer import CASES_DIR, SealedExamRunner  # noqa: E402


def ref_files(case_id: str) -> dict[str, str]:
    root = CASES_DIR / case_id / "reference"
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
    return out


def stub_files(case_id: str, kind: str) -> dict[str, str]:
    if kind == "fastapi":
        return {
            "app/__init__.py": "",
            "app/main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
            "README.md": "# stub\n",
        }
    return {"solution.py": "# unimplemented stub\nx = 1\n"}


def main() -> int:
    specs = {s["id"]: s for s in (EASY_CASES + MEDIUM_CASES + HARD_CASES)}
    runner = SealedExamRunner(mode="docker", timeout_sec=140.0)
    ids = sorted(specs.keys())

    def run_one(kind_job: tuple[str, str]) -> dict:
        cid, phase = kind_job
        files = ref_files(cid) if phase == "ref" else stub_files(cid, specs[cid]["kind"])
        res = runner.score(cid, files, run_key=f"selfcheck_{phase}_{cid}")
        return res

    t0 = time.perf_counter()
    jobs = [(cid, "ref") for cid in ids]
    with ThreadPoolExecutor(max_workers=6) as ex:
        refs = list(ex.map(run_one, jobs))

    ref_ok = True
    print("=== Positive reference check (Docker offline sandbox) ===", flush=True)
    for r in refs:
        good = bool(r["success"]) and r["case_score"] == 1.0
        ref_ok = ref_ok and good
        print(
            f"{r['case_id']}: score={r['case_score']} pytest={r.get('pytest_passed')}/{r.get('pytest_total')} "
            f"acc={r.get('acceptance_passed')}/{r.get('acceptance_total')} static={r['static_rule_score']} "
            f"ok={good} ({r.get('exam_duration_sec')}s)",
            flush=True,
        )
        if not good:
            print("  FAILED detail:", json.dumps({
                "error": r.get("exam_error"),
                "items": [x for x in r.get("acceptance_items", []) if not x.get("passed")],
                "deductions": r.get("static_deductions"),
                "stdout": str(r.get("stdout_tail"))[-1000:],
            }, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(max_workers=6) as ex:
        negs = list(ex.map(run_one, [(cid, "neg") for cid in ids]))
    neg_ok = True
    neg_pass_count = sum(1 for r in negs if r["success"])
    print(f"=== Negative control: {len(negs) - neg_pass_count}/30 stubs rejected ===", flush=True)
    for r in negs:
        if r["success"] or float(r["pytest_pass_rate"]) >= 0.85:
            neg_ok = False
            print(f"  UNEXPECTED PASS stub {r['case_id']}: score={r['case_score']} pytest={r['pytest_pass_rate']}", flush=True)

    summary = {
        "total_cases": len(ids),
        "reference_perfect_count": sum(1 for r in refs if r["case_score"] == 1.0 and r["success"]),
        "reference_all_passed": ref_ok,
        "negative_stubs_rejected": len(negs) - neg_pass_count,
        "negative_control_passed": neg_ok,
        "duration_sec": round(time.perf_counter() - t0, 2),
        "case_details": [
            {
                "case_id": r["case_id"],
                "case_score": r["case_score"],
                "pytest_pass_rate": r["pytest_pass_rate"],
                "pytest_passed": r.get("pytest_passed"),
                "pytest_total": r.get("pytest_total"),
                "acceptance_pass_rate": r["acceptance_pass_rate"],
                "static_rule_score": r["static_rule_score"],
            }
            for r in refs
        ],
    }
    out_dir = BENCH_DIR / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "selfcheck_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Self-check result: reference_all_passed={ref_ok}, negative_control_passed={neg_ok}, elapsed={summary['duration_sec']}s", flush=True)
    return 0 if (ref_ok and neg_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
