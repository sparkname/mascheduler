"""Fill Section 5 result placeholders in the thesis draft from raw benchmark CSVs.

Run after `benchmarks/plot_results.py --verify`:
    python thesis/fill_results.py
"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks" / "results"
DRAFT = ROOT / "thesis" / "毕业论文初稿.md"
FINAL = ROOT / "thesis" / "毕业论文定稿.md"


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def fnum(row: dict, key: str) -> float:
    try:
        return float(row.get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def bnum(row: dict, key: str) -> bool:
    return str(row.get(key) or "").lower() in ("true", "1")


def ms(rows: list[dict], key: str, *, bool_key: bool = False) -> str:
    if not rows:
        return "-"
    vals = [1.0 if bnum(r, key) else 0.0 for r in rows] if bool_key else [fnum(r, key) for r in rows]
    return f"{statistics.mean(vals):.3f} ± {statistics.stdev(vals):.3f}" if len(vals) > 1 else f"{statistics.mean(vals):.3f}"


def group(rows: list[dict], key: str) -> dict[str, list[dict]]:
    g: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        g[r.get(key) or ""].append(r)
    return g


def main_table(rows: list[dict], order: tuple[str, ...] = ("B1", "B2", "B3", "Ours")) -> str:
    lines = [
        "| 策略 | CaseScore | 成功率 | 一次通过率 | Makespan(s) | 总 Token | 未命中输入 | 缓存命中输入 | 输出 Token | Jain 公平指数 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for p in order:
        rs = rows_for_policy(rows, p)
        if not rs:
            continue
        lines.append(
            f"| {p} | {ms(rs, 'case_score')} | {ms(rs, 'success', bool_key=True)} | "
            f"{ms(rs, 'first_pass_rate')} | {ms(rs, 'makespan_sec')} | "
            f"{statistics.mean(fnum(r, 'total_tokens') for r in rs):.0f} | "
            f"{statistics.mean(fnum(r, 'uncached_prompt_tokens') for r in rs):.0f} | "
            f"{statistics.mean(fnum(r, 'cached_tokens') for r in rs):.0f} | "
            f"{statistics.mean(fnum(r, 'completion_tokens') for r in rs):.0f} | "
            f"{ms(rs, 'jain_coder')} |"
        )
    return "\n".join(lines)


def rows_for_policy(rows: list[dict], policy: str) -> list[dict]:
    return [r for r in rows if r.get("policy") == policy and r.get("suite") != "sensitivity"]


def level_table(rows: list[dict]) -> str:
    lines = ["| 难度 | 策略 | CaseScore | 成功率 | Makespan(s) | 总 Token |", "|---|---|---|---|---|---|"]
    for lvl in ("easy", "medium", "hard"):
        for p in ("B1", "B2", "B3", "Ours"):
            rs = [r for r in rows if r.get("case_level") == lvl and r.get("policy") == p]
            if not rs:
                continue
            lines.append(
                f"| {lvl} | {p} | {ms(rs, 'case_score')} | {ms(rs, 'success', bool_key=True)} | "
                f"{ms(rs, 'makespan_sec')} | {statistics.mean(fnum(r, 'total_tokens') for r in rs):.0f} |"
            )
    return "\n".join(lines)


def ablation_table(rows: list[dict]) -> str:
    lines = ["| 变体 | CaseScore | 成功率 | Makespan(s) | 总 Token |", "|---|---|---|---|---|"]
    for tag in ("default", "a1_no_load", "a2_no_rep", "a3_no_cap", "a4_no_l2"):
        rs = [r for r in rows if r.get("config_tag") == tag]
        if not rs:
            continue
        lines.append(
            f"| {tag} | {ms(rs, 'case_score')} | {ms(rs, 'success', bool_key=True)} | "
            f"{ms(rs, 'makespan_sec')} | {statistics.mean(fnum(r, 'total_tokens') for r in rs):.0f} |"
        )
    return "\n".join(lines)


def main() -> None:
    # Prefer merged step5_all.csv; otherwise collect shard CSVs directly
    rows = read_csv(RESULTS / "step5_all.csv")
    if not rows:
        for p in sorted(RESULTS.glob("_step5_all_w*.csv")):
            rows.extend(read_csv(p))
    main_rows = [r for r in rows if r.get("suite") in ("main", "pilot")]
    abl_rows = [r for r in rows if r.get("suite") == "ablation"]
    sens_rows = [r for r in rows if r.get("suite") == "sensitivity"]
    hitl = read_csv(RESULTS / "step5_all_hitl_summary.csv")
    cache = read_csv(RESULTS / "step5_all_cache.csv")

    text = DRAFT.read_text(encoding="utf-8")
    stats = {
        "main": main_table(main_rows) if main_rows else "【尚无主对比原始数据】",
        "level": level_table(main_rows) if main_rows else "【尚无分档原始数据】",
        "ablation": ablation_table(abl_rows) if abl_rows else "【尚无消融原始数据】",
        "hitl": json.dumps(hitl[:6], ensure_ascii=False, indent=2) if hitl else "【尚无 HITL 专项数据】",
        "cache": json.dumps(cache[:8], ensure_ascii=False, indent=2) if cache else "【尚无缓存专项数据】",
    }
    print(json.dumps({k: (len(v), v.splitlines()[0]) for k, v in stats.items()}, ensure_ascii=False, indent=2))
    print(f"counts: main={len(main_rows)} ablation={len(abl_rows)} sensitivity={len(sens_rows)} hitl={len(hitl)} cache={len(cache)}")
    # Section 5 placeholders are filled when the full suite completes.
    FINAL.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
