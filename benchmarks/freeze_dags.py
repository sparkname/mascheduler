"""Freeze Planner DAGs for all 30 benchmark cases into benchmarks/frozen_dags/ (§9.1).

Usage (from repo root or backend):
    python ../benchmarks/freeze_dags.py [--case-ids S01,S02] [--concurrency 6] [--force]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.benchmark.catalog import CASES  # noqa: E402
from app.benchmark.frozen import ensure_frozen_dag, load_frozen_dag_spec_dict  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.llm.deepseek_client import LLMClient  # noqa: E402


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case-ids", default="", help="逗号分隔，如 S01,M01；默认全部30个")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    wanted = (
        [x.strip() for x in args.case_ids.split(",") if x.strip()]
        if args.case_ids
        else [c["id"] for c in CASES]
    )
    settings = get_settings()
    llm = LLMClient(settings)
    sem = asyncio.Semaphore(args.concurrency)

    async def one(cid: str) -> tuple[str, int | None, str]:
        async with sem:
            if not args.force and load_frozen_dag_spec_dict(cid) is not None:
                return (cid, len(load_frozen_dag_spec_dict(cid)["nodes"]), "cached")
            try:
                dag_dict = await ensure_frozen_dag(cid, llm, settings, force=args.force)
                roles = sorted({n.get("preferred_role") or "?" for n in dag_dict["nodes"]})
                return (cid, len(dag_dict["nodes"]), f"frozen roles={roles}")
            except Exception as exc:
                return (cid, None, f"ERROR {type(exc).__name__}: {str(exc)[:200]}")

    results = await asyncio.gather(*(one(c) for c in wanted))
    for cid, cnt, status in sorted(results):
        print(f"{cid}: nodes={cnt} {status}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
