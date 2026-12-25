"""Thesis figure & table generator for Step 5 (§11.2, DoD).

Generates 7 publication-grade figures (dpi=300 PNG + PDF vector) with English
axes/legends/ticks and the固定色板:
    B1 #94A3B8, B2 #38BDF8, B3 #F59E0B, Ours #0F766E
and Tables 1-4 as CSV + Markdown + LaTeX.

Every plotted number is computed from raw run CSVs and recorded in
`paper_figures_manifest.json`; `--verify` independently recomputes all numbers
from CSVs and asserts exact consistency.

Usage:
    python benchmarks/plot_results.py [--results-dir benchmarks/results] [--verify]
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable

csv.field_size_limit(16 * 1024 * 1024)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO_ROOT / "benchmarks"
for p in (str(BENCH_DIR), str(REPO_ROOT / "backend")):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.benchmark.catalog import CASES  # noqa: E402
from app.benchmark.frozen import load_frozen_record  # noqa: E402
from run_all import ABLATION_CASES  # noqa: E402

PALETTE = {
    "B1": "#94A3B8",
    "B2": "#38BDF8",
    "B3": "#F59E0B",
    "Ours": "#0F766E",
    "A1": "#94A3B8",
    "A2": "#38BDF8",
    "A3": "#F59E0B",
    "A4": "#6366F1",
    "coder1": "#0F766E",
    "coder2": "#5EEAD4",
    "hitl_baseline": "#94A3B8",
    "hitl_ours": "#0F766E",
    "pre_resume": "#E2E8F0",
}
POLICY_ORDER = ("B1", "B2", "B3", "Ours")
ABLATION_ORDER = ("Ours", "A1", "A2", "A3", "A4")

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "axes.unicode_minus": False,
        "axes.titlesize": 11,
        "axes.labelsize": 10,
        "xtick.labelsize": 9,
        "ytick.labelsize": 9,
        "legend.fontsize": 9,
        "figure.dpi": 120,
        "savefig.facecolor": "white",
        "figure.facecolor": "white",
        "axes.grid": True,
        "grid.alpha": 0.22,
        "grid.linewidth": 0.7,
        "axes.spines.top": False,
        "axes.spines.right": False,
    }
)


# =============================================================================
# Data loading & pure aggregation (reused by --verify)
# =============================================================================


def read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def load_results(results_dir: Path, pattern: str = "*.csv") -> dict[str, Any]:
    data: dict[str, Any] = {
        "runs": [],
        "hitl_summary": [],
        "hitl_gantt": [],
        "cache": [],
        "files": [],
    }
    for p in sorted(results_dir.glob(pattern)):
        if p.is_dir() or p.name.startswith("_") or any(part.startswith("_") for part in p.parts):
            continue
        name = p.name.lower()
        if name.endswith("_hitl_summary.csv"):
            data["hitl_summary"].extend(read_csv(p))
            data["files"].append(p.name)
            continue
        if name.endswith("_hitl_gantt.csv"):
            data["hitl_gantt"].extend(read_csv(p))
            data["files"].append(p.name)
            continue
        if name.endswith("_cache.csv"):
            data["cache"].extend(read_csv(p))
            data["files"].append(p.name)
            continue
        if "table_" in name or "summary" in name or "manifest" in name:
            continue
        rows = read_csv(p)
        if not rows or "policy" not in rows[0] or "case_id" not in rows[0]:
            continue
        data["runs"].extend(rows)
        data["files"].append(p.name)
    return data


def _f(row: dict[str, Any], key: str, default: float = 0.0) -> float:
    try:
        return float(row.get(key) or default)
    except (TypeError, ValueError):
        return default


def _b(row: dict[str, Any], key: str) -> bool:
    v = str(row.get(key) or "").lower()
    return v in ("true", "1", "yes")


def mean_std(rows: list[dict[str, Any]], key: str, *, bool_key: bool = False) -> tuple[float, float]:
    vals = [(1.0 if _b(r, key) else 0.0) if bool_key else _f(r, key) for r in rows]
    if not vals:
        return 0.0, 0.0
    m = sum(vals) / len(vals)
    var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1) if len(vals) > 1 else 0.0
    return round(m, 6), round(math.sqrt(var), 6)


def suite_rows(runs: list[dict[str, Any]], suite: str) -> list[dict[str, Any]]:
    return [r for r in runs if str(r.get("suite") or "main") == suite]


def main_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Rows for main 4-policy comparison (suite='main' or pilot when no main exists)."""
    r = suite_rows(data["runs"], "main")
    return r if r else suite_rows(data["runs"], "pilot")


def ablation_ours_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Reuse Ours rows from main for the 15 ablation cases, matched by (case_id, repeat_idx)."""
    main = [r for r in main_rows(data) if r["policy"] == "Ours" and r["case_id"] in ABLATION_CASES]
    if main:
        return main
    return [r for r in data["runs"] if r["policy"] == "Ours" and r["case_id"] in ABLATION_CASES]


def ablation_rows(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out = {"Ours": ablation_ours_rows(data)}
    for p in ("A1", "A2", "A3", "A4"):
        out[p] = [r for r in suite_rows(data["runs"], "ablation") if r["policy"] == p]
    return out


def sensitivity_rows(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for tag in ("theta=", "w_load="):
        cfg = sorted({str(r.get("config_tag") or "") for r in data["runs"] if tag in str(r.get("config_tag") or "")})
        for t in cfg:
            out[t] = [r for r in data["runs"] if str(r.get("config_tag") or "") == t]
    return out


def policy_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    out: dict[str, Any] = {"n": len(rows)}
    for k in (
        "success", "first_pass_rate", "case_score", "makespan_sec",
        "uncached_prompt_tokens", "cached_tokens", "completion_tokens", "total_tokens",
        "cost_yuan", "jain_coder", "jain_coder_count", "avg_retry", "retry_total",
        "coder1_busy_sec", "coder2_busy_sec",
    ):
        m, s = mean_std(rows, k, bool_key=(k == "success"))
        out[f"{k}_mean"] = m
        out[f"{k}_std"] = s
    return out


def aggregate_policies(rows: list[dict[str, Any]], order: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    return {p: policy_stats([r for r in rows if r["policy"] == p]) for p in order}


# =============================================================================
# Generic plot / table writers
# =============================================================================


def save_fig(fig: plt.Figure, stem: str, out_dir: Path) -> str:
    png = out_dir / f"{stem}.png"
    pdf = out_dir / f"{stem}.pdf"
    fig.savefig(png, dpi=300, bbox_inches="tight")
    fig.savefig(pdf, bbox_inches="tight")
    plt.close(fig)
    return png.name


def write_table(name: str, headers: list[str], rows: list[list[Any]], out_dir: Path) -> str:
    def fmt(v: Any) -> str:
        if isinstance(v, float):
            return f"{v:.4f}".rstrip("0").rstrip(".") if v != 0 else "0"
        return str(v)

    csv_path = out_dir / f"table_{name}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(rows)

    md_path = out_dir / f"table_{name}.md"
    md = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    md.extend("| " + " | ".join(fmt(v) for v in r) + " |" for r in rows)
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")

    tex_path = out_dir / f"table_{name}.tex"
    esc = lambda s: str(s).replace("_", r"\_").replace("%", r"\%").replace("&", r"\&")
    tex = [
        r"\begin{table}[t]",
        r"\centering",
        r"\caption{" + esc(name.replace("_", " ")) + r"}",
        r"\begin{tabular}{" + "l" + "r" * (len(headers) - 1) + r"}",
        r"\toprule",
        " & ".join(esc(h) for h in headers) + r" \\",
        r"\midrule",
    ]
    tex.extend(" & ".join(esc(fmt(v)) for v in r) + r" \\" for r in rows)
    tex.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}"])
    tex_path.write_text("\n".join(tex) + "\n", encoding="utf-8")
    return csv_path.name


def _bar_with_std(ax, xs, means, stds, color, label=None, width=0.34, offset=0.0, hatch=None):
    bars = ax.bar(
        np.array(xs) + offset, means, width, yerr=stds, capsize=3,
        color=color, label=label, edgecolor="white", linewidth=0.6,
        error_kw={"ecolor": "#334155", "elinewidth": 1.0, "capthick": 1.0}, hatch=hatch,
    )
    return bars


# =============================================================================
# Fig 1: Success Rate & First-Pass Rate
# =============================================================================


def fig1_success(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    agg = aggregate_policies(main_rows(data), POLICY_ORDER)
    xs = np.arange(len(POLICY_ORDER))
    sr = [agg[p].get("success_mean", 0.0) * 100 for p in POLICY_ORDER]
    sr_s = [agg[p].get("success_std", 0.0) * 100 for p in POLICY_ORDER]
    fp = [agg[p].get("first_pass_rate_mean", 0.0) * 100 for p in POLICY_ORDER]
    fp_s = [agg[p].get("first_pass_rate_std", 0.0) * 100 for p in POLICY_ORDER]

    fig, ax = plt.subplots(figsize=(7.4, 4.0))
    _bar_with_std(ax, xs, sr, sr_s, "#FFFFFF", label="End-to-End Success Rate", offset=-0.18)
    for b, p in zip(ax.patches[:4], POLICY_ORDER):
        b.set_facecolor(PALETTE[p])
        b.set_edgecolor(PALETTE[p])
    _bar_with_std(ax, xs, fp, fp_s, "#FFFFFF", label="Node First-Pass Rate", offset=0.18)
    for b, p in zip(ax.patches[4:8], POLICY_ORDER):
        b.set_facecolor(PALETTE[p])
        b.set_edgecolor("white")
        b.set_hatch("//")
        b.set_alpha(0.72)
    ax.set_xticks(xs)
    ax.set_xticklabels(POLICY_ORDER)
    ax.set_ylabel("Percentage (%)")
    ax.set_ylim(0, 108)
    ax.set_title("Fig. 1  Task Success Rate & First-Pass Rate (Sealed Exam)")
    ax.legend(frameon=False, ncol=2, loc="upper left")
    return save_fig(fig, "fig1_success_rate", out_dir), {"success_rate": sr, "success_std": sr_s, "first_pass_rate": fp, "first_pass_std": fp_s}


# =============================================================================
# Fig 2: Makespan boxplot by difficulty
# =============================================================================


def fig2_makespan(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    rows = main_rows(data)
    fig, axes = plt.subplots(1, 3, figsize=(11.2, 3.8), sharey=False)
    payload: dict[str, Any] = {}
    for ax, (level, title) in zip(axes, [("easy", "Easy (S01-S10)"), ("medium", "Medium (M01-M10)"), ("hard", "Hard (C01-C10)")]):
        series = [[_f(r, "makespan_sec") for r in rows if r["policy"] == p and str(r.get("case_level")) == level] for p in POLICY_ORDER]
        try:
            bp = ax.boxplot(series, tick_labels=list(POLICY_ORDER), patch_artist=True, showfliers=True, widths=0.55, medianprops={"color": "#1E293B", "linewidth": 1.3})
        except TypeError:  # matplotlib < 3.9
            bp = ax.boxplot(series, labels=list(POLICY_ORDER), patch_artist=True, showfliers=True, widths=0.55, medianprops={"color": "#1E293B", "linewidth": 1.3})
        for box, p in zip(bp["boxes"], POLICY_ORDER):
            box.set_facecolor(PALETTE[p])
            box.set_alpha(0.78)
            box.set_edgecolor("#334155")
        for flier in bp["fliers"]:
            flier.set(marker="o", markersize=3, alpha=0.5, markeredgecolor="#475569")
        ax.set_title(title)
        ax.set_ylabel("Makespan (s)" if ax is axes[0] else "")
        payload[level] = {p: sorted(v) for p, v in zip(POLICY_ORDER, series)}
    fig.suptitle("Fig. 2  End-to-End Makespan Distribution by Case Difficulty", y=1.02)
    return save_fig(fig, "fig2_makespan_boxplot", out_dir), payload


# =============================================================================
# Fig 3: Token consumption breakdown (3 non-overlapping segments)
# =============================================================================


def fig3_tokens(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    agg = aggregate_policies(main_rows(data), POLICY_ORDER)
    unc = [agg[p].get("uncached_prompt_tokens_mean", 0.0) / 1000 for p in POLICY_ORDER]
    hit = [agg[p].get("cached_tokens_mean", 0.0) / 1000 for p in POLICY_ORDER]
    outp = [agg[p].get("completion_tokens_mean", 0.0) / 1000 for p in POLICY_ORDER]
    fig, ax = plt.subplots(figsize=(7.4, 4.0))
    ax.bar(POLICY_ORDER, unc, color="#CBD5E1", label="Input (Uncached)")
    ax.bar(POLICY_ORDER, hit, bottom=unc, color="#38BDF8", label="Input (Cache Hit)")
    ax.bar(POLICY_ORDER, outp, bottom=[a + b for a, b in zip(unc, hit)], color="#0F766E", label="Output")
    ax.set_ylabel("Tokens per Run (thousands)")
    ax.set_title("Fig. 3  Token Consumption Breakdown")
    ax.legend(frameon=False, loc="upper left")
    return save_fig(fig, "fig3_token_breakdown", out_dir), {
        "uncached_prompt_tokens_k": unc, "cached_tokens_k": hit, "completion_tokens_k": outp
    }


# =============================================================================
# Fig 4: Coder busy-time share + Jain fairness
# =============================================================================


def fig4_fairness(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    agg = aggregate_policies(main_rows(data), POLICY_ORDER)
    c1 = [agg[p].get("coder1_busy_sec_mean", 0.0) for p in POLICY_ORDER]
    c2 = [agg[p].get("coder2_busy_sec_mean", 0.0) for p in POLICY_ORDER]
    totals = [a + b for a, b in zip(c1, c2)]
    s1 = [100.0 * a / t if t > 0 else 50.0 for a, t in zip(c1, totals)]
    s2 = [100.0 * b / t if t > 0 else 50.0 for b, t in zip(c2, totals)]
    jain = [agg[p].get("jain_coder_mean", 0.0) for p in POLICY_ORDER]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.6, 3.9))
    ax1.bar(POLICY_ORDER, s1, color=PALETTE["coder1"], label="CoderAgent-1")
    ax1.bar(POLICY_ORDER, s2, bottom=s1, color=PALETTE["coder2"], label="CoderAgent-2")
    ax1.set_ylabel("Coder Busy Time Share (%)")
    ax1.set_title("Coder Dual-Instance Load Share")
    ax1.set_ylim(0, 105)
    ax1.legend(frameon=False, loc="lower right")

    ax2.bar(POLICY_ORDER, jain, color=[PALETTE[p] for p in POLICY_ORDER], edgecolor="white")
    ax2.axhline(0.5, color="#EF4444", linestyle="--", linewidth=1.0, label="Theoretical min (0.5)")
    ax2.set_ylim(0.45, 1.02)
    ax2.set_ylabel("Jain Fairness Index")
    ax2.set_title("Load Balance Fairness (Busy Time)")
    ax2.legend(frameon=False, loc="lower right")
    fig.suptitle("Fig. 4  Load Balance & Fairness on Dual Coder Instances", y=1.02)
    return save_fig(fig, "fig4_load_fairness", out_dir), {
        "coder1_share_pct": s1, "coder2_share_pct": s2, "jain_coder": jain
    }


# =============================================================================
# Fig 5: Ablation success rate & makespan
# =============================================================================


def fig5_ablation(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    ab = ablation_rows(data)
    stats = {p: policy_stats(rows) for p, rows in ab.items()}
    xs = np.arange(len(ABLATION_ORDER))
    sr = [stats[p].get("success_mean", 0.0) * 100 for p in ABLATION_ORDER]
    sr_s = [stats[p].get("success_std", 0.0) * 100 for p in ABLATION_ORDER]
    ms = [stats[p].get("makespan_sec_mean", 0.0) for p in ABLATION_ORDER]
    ms_s = [stats[p].get("makespan_sec_std", 0.0) for p in ABLATION_ORDER]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.6, 3.9))
    _bar_with_std(ax1, xs, sr, sr_s, [PALETTE[p] for p in ABLATION_ORDER], width=0.58)
    ax1.set_xticks(xs)
    ax1.set_xticklabels(ABLATION_ORDER)
    ax1.set_ylabel("Success Rate (%)")
    ax1.set_ylim(0, 108)
    ax1.set_title("Success Rate (15 Representative Cases)")

    _bar_with_std(ax2, xs, ms, ms_s, [PALETTE[p] for p in ABLATION_ORDER], width=0.58)
    ax2.set_xticks(xs)
    ax2.set_xticklabels(ABLATION_ORDER)
    ax2.set_ylabel("Mean Makespan (s)")
    ax2.set_title("End-to-End Makespan")
    fig.suptitle("Fig. 5  Ablation Study: Ours vs. A1-A4", y=1.02)
    return save_fig(fig, "fig5_ablation", out_dir), {
        "success_rate": sr, "success_std": sr_s, "makespan_sec": ms, "makespan_std": ms_s
    }


# =============================================================================
# Fig 6: Sensitivity of theta_cap and w_load
# =============================================================================


def fig6_sensitivity(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    sens = sensitivity_rows(data)
    theta_tags = sorted([t for t in sens if t.startswith("theta=")], key=lambda x: float(x.split("=")[1]))
    wload_tags = sorted([t for t in sens if t.startswith("w_load=")], key=lambda x: float(x.split("=")[1]))
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.0, 3.9))
    payload: dict[str, Any] = {}

    for ax, tags, xlabel, default_x, key_name in [
        (ax1, theta_tags, "Capability Gap Threshold (theta)", 0.6, "theta"),
        (ax2, wload_tags, "Load Weight (w_load)", 0.25, "w_load"),
    ]:
        if not tags:
            ax.text(0.5, 0.5, "No sensitivity data", ha="center", va="center", transform=ax.transAxes)
            continue
        xs = [float(t.split("=")[1]) for t in tags]
        sr = [policy_stats(sens[t]).get("success_mean", 0.0) * 100 for t in tags]
        ms = [policy_stats(sens[t]).get("makespan_sec_mean", 0.0) for t in tags]
        ax.plot(xs, sr, "o-", color="#0F766E", linewidth=2.0, markersize=5, label="Success Rate (%)")
        ax.set_xlabel(xlabel)
        ax.set_ylabel("Success Rate (%)", color="#0F766E")
        ax.tick_params(axis="y", labelcolor="#0F766E")
        ax2y = ax.twinx()
        ax2y.plot(xs, ms, "s--", color="#F59E0B", linewidth=1.8, markersize=5, label="Makespan (s)")
        ax2y.set_ylabel("Mean Makespan (s)", color="#F59E0B")
        ax2y.tick_params(axis="y", labelcolor="#F59E0B")
        ax2y.grid(False)
        if default_x in xs:
            idx = xs.index(default_x)
            ax.scatter([default_x], [sr[idx]], s=110, facecolors="none", edgecolors="#0F766E", linewidths=2, zorder=5)
            ax.annotate("default", (default_x, sr[idx]), textcoords="offset points", xytext=(6, 8), fontsize=8, color="#0F766E")
        ax.set_xticks(xs)
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2y.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, frameon=False, loc="best")
        payload[key_name] = {"values": xs, "success_rate": sr, "makespan_sec": ms}

    fig.suptitle("Fig. 6  Parameter Sensitivity of theta and w_load", y=1.02)
    fig.subplots_adjust(wspace=0.62)
    return save_fig(fig, "fig6_sensitivity", out_dir), payload


# =============================================================================
# Fig 7: HITL full-rerun vs local-resume Gantt
# =============================================================================


def fig7_hitl_gantt(data: dict[str, Any], out_dir: Path) -> tuple[str, dict[str, Any]]:
    gantt = data["hitl_gantt"]
    summary = {str(r.get("mode")): r for r in data["hitl_summary"]}
    modes = ["Full Rerun (Baseline)", "Local Resume (Ours)"]
    fig, axes = plt.subplots(2, 1, figsize=(10.6, 6.2), sharex=True)
    payload: dict[str, Any] = {}
    for ax, mode in zip(axes, modes):
        rows = [r for r in gantt if str(r.get("mode")) == mode]
        if not rows:
            ax.text(0.5, 0.5, "No HITL Gantt data", ha="center", va="center", transform=ax.transAxes)
            ax.set_title(mode)
            continue
        node_ids = sorted({str(r["node_id"]) for r in rows})
        ymap = {nid: i for i, nid in enumerate(node_ids)}
        resume_off = summary.get(mode, {}).get("resume_offset_sec")
        try:
            resume_off = float(resume_off)
        except (TypeError, ValueError):
            resume_off = None
        color = PALETTE["hitl_baseline"] if "Full" in mode else PALETTE["hitl_ours"]
        for r in rows:
            start = _f(r, "start_sec")
            dur = max(0.01, _f(r, "duration_sec"))
            phase = str(r.get("phase") or "")
            ax.barh(
                ymap[str(r["node_id"])], dur, left=start, height=0.58,
                color=PALETTE["pre_resume"] if phase == "pre_resume" else color,
                edgecolor="white", linewidth=0.5,
                alpha=0.85 if phase == "recovery" else 0.9,
            )
        if resume_off is not None:
            ax.axvline(resume_off, color="#EF4444", linestyle="--", linewidth=1.2, label="HITL Resume Point")
        srow = summary.get(mode, {})
        saving = srow.get("recovery_saving_pct") or srow.get("recovery_saving_ratio")
        rerun = srow.get("rerun_node_ids") or ""
        ax.set_title(f"{mode}  |  rerun nodes: {rerun}  |  recovery saving: {saving}%", loc="left")
        ax.set_yticks(range(len(node_ids)))
        ax.set_yticklabels(node_ids)
        ax.legend(frameon=False, loc="upper right")
        payload[mode] = {
            "resume_offset_sec": resume_off,
            "recovery_saving_pct": saving,
            "rerun_node_ids": rerun,
            "bars": [
                {"node_id": r["node_id"], "phase": r.get("phase"), "start_sec": _f(r, "start_sec"), "duration_sec": _f(r, "duration_sec")}
                for r in rows
            ],
        }
    axes[-1].set_xlabel("Time from Workflow Start (s)")
    fig.suptitle("Fig. 7  HITL Recovery Gantt: Full Graph Re-run vs. Local Checkpoint Resume", y=1.01)
    return save_fig(fig, "fig7_hitl_gantt", out_dir), payload


# =============================================================================
# Tables 1-4
# =============================================================================


def generate_tables(data: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    manifest: dict[str, Any] = {}

    # Table 1: Strategy hyperparameters
    t1_headers = ["Strategy", "Scoring Rule", "Key Parameters", "Cache / HITL"]
    t1_rows = [
        ["B1", "Round-Robin", "cyclic agent index", "off / off"],
        ["B2", "Load-First", "argmax free slots", "off / off"],
        ["B3", "Capability-Greedy", "argmax Cap(a,n)", "off / off"],
        ["Ours", "4D weighted score", "w_cap=0.40, w_rep=0.25, w_load=0.25, w_sem=0.10; theta=0.60; EWMA alpha=0.2; L0-L3", "off / off"],
        ["Common", "Fairness settings", "frozen DAG, temp=0.2, thinking=disabled, max_retries=3, 1P/1D/2C/1T/1DR", "off / off"],
    ]
    manifest["table1"] = write_table("1_strategies", t1_headers, t1_rows, out_dir)

    # Table 2: 30-case dataset statistics from frozen DAGs & sealed tests
    t2_headers = ["Level", "Cases", "Avg Nodes", "Avg Edges", "Avg Pytest Tests", "Kinds"]
    t2_rows = []
    for level, label in (("easy", "Easy"), ("medium", "Medium"), ("hard", "Hard")):
        cs = [c for c in CASES if c["level"] == level]
        nodes_l, edges_l, tests_l = [], [], []
        for c in cs:
            rec = load_frozen_record(c["id"])
            dag = rec["dag"] if rec else {"nodes": [], "edges": []}
            nodes_l.append(len(dag.get("nodes") or []))
            edges_l.append(sum(len(n.get("depends_on") or []) for n in (dag.get("nodes") or [])))
            test_p = BENCH_DIR / "cases" / c["id"] / "test_case.py"
            tests_l.append(sum(1 for line in test_p.read_text(encoding="utf-8").splitlines() if line.strip().startswith("def test_")) if test_p.exists() else 0)
        t2_rows.append([
            label, len(cs),
            round(sum(nodes_l) / max(1, len(nodes_l)), 2),
            round(sum(edges_l) / max(1, len(edges_l)), 2),
            round(sum(tests_l) / max(1, len(tests_l)), 2),
            ", ".join(sorted({c["kind"] for c in cs})),
        ])
    t2_rows.append(["Total", len(CASES), "-", "-", "-", "module, fastapi"])
    manifest["table2"] = write_table("2_cases", t2_headers, t2_rows, out_dir)

    # Table 3: Main policy comparison (mean +/- std)
    agg = aggregate_policies(main_rows(data), POLICY_ORDER)
    t3_headers = ["Policy", "Success%", "First-Pass%", "CaseScore", "Makespan(s)", "Tokens", "CachedTok", "Cost(CNY)", "Jain", "AvgRetry"]
    t3_rows = []
    for p in POLICY_ORDER:
        a = agg[p]
        if not a.get("n"):
            continue
        t3_rows.append([
            p,
            f"{100*a['success_mean']:.1f} ± {100*a['success_std']:.1f}",
            f"{100*a['first_pass_rate_mean']:.1f} ± {100*a['first_pass_rate_std']:.1f}",
            f"{a['case_score_mean']:.3f} ± {a['case_score_std']:.3f}",
            f"{a['makespan_sec_mean']:.1f} ± {a['makespan_sec_std']:.1f}",
            f"{a['total_tokens_mean']:.0f} ± {a['total_tokens_std']:.0f}",
            f"{a['cached_tokens_mean']:.0f}",
            f"{a['cost_yuan_mean']:.4f}",
            f"{a['jain_coder_mean']:.3f} ± {a['jain_coder_std']:.3f}",
            f"{a['avg_retry_mean']:.3f}",
        ])
    if t3_rows:
        manifest["table3"] = write_table("3_main_results", t3_headers, t3_rows, out_dir)
        manifest["table3_data"] = agg

    # Table 4: Ablation
    ab = {p: policy_stats(rows) for p, rows in ablation_rows(data).items()}
    base = ab.get("Ours", {})
    t4_headers = ["Variant", "Removed Component", "Success%", "First-Pass%", "Makespan(s)", "Tokens", "Jain", "Delta Success(pp)"]
    removed = {"Ours": "None (full)", "A1": "w_load = 0", "A2": "w_rep = 0", "A3": "w_cap = 0", "A4": "L2 degradation"}
    t4_rows = []
    for p in ABLATION_ORDER:
        a = ab.get(p, {})
        if not a.get("n"):
            continue
        delta = 100.0 * (a.get("success_mean", 0.0) - base.get("success_mean", 0.0))
        t4_rows.append([
            p, removed[p],
            f"{100*a['success_mean']:.1f} ± {100*a['success_std']:.1f}",
            f"{100*a['first_pass_rate_mean']:.1f}",
            f"{a['makespan_sec_mean']:.1f} ± {a['makespan_sec_std']:.1f}",
            f"{a['total_tokens_mean']:.0f}",
            f"{a['jain_coder_mean']:.3f}",
            f"{delta:+.1f}",
        ])
    if t4_rows:
        manifest["table4"] = write_table("4_ablation", t4_headers, t4_rows, out_dir)
        manifest["table4_data"] = ab
    return manifest


def generate_all(results_dir: Path | None = None, pattern: str = "*.csv", *, verify: bool = False) -> dict[str, Any]:
    out_dir = results_dir or (BENCH_DIR / "results")
    out_dir.mkdir(parents=True, exist_ok=True)
    data = load_results(out_dir, pattern)
    manifest: dict[str, Any] = {"pattern": pattern, "source_files": data["files"], "figures": {}, "tables": generate_tables(data, out_dir)}

    generators: list[tuple[str, Callable, bool]] = [
        ("fig1", fig1_success, bool(main_rows(data))),
        ("fig2", fig2_makespan, bool(main_rows(data))),
        ("fig3", fig3_tokens, bool(main_rows(data))),
        ("fig4", fig4_fairness, bool(main_rows(data))),
        ("fig5", fig5_ablation, all(bool(v) for v in ablation_rows(data).values())),
        ("fig6", fig6_sensitivity, bool(sensitivity_rows(data))),
        ("fig7", fig7_hitl_gantt, bool(data["hitl_gantt"])),
    ]
    for name, fn, has_data in generators:
        if not has_data:
            print(f"[plot_results] {name} skipped (no matching raw CSV data yet)", flush=True)
            continue
        try:
            fname, payload = fn(data, out_dir)
            manifest["figures"][name] = {"file": fname, "data": payload}
            print(f"[plot_results] {name} -> {fname}", flush=True)
        except Exception as exc:
            print(f"[plot_results] {name} skipped: {type(exc).__name__}: {exc}", flush=True)

    manifest_path = out_dir / "paper_figures_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if verify:
        report = verify_manifest(out_dir, manifest_path, pattern=pattern)
        (out_dir / "verify_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[plot_results] VERIFY {'OK' if report['ok'] else 'FAILED'} ({report['checked']}/{report['total']})", flush=True)
        if not report["ok"]:
            raise RuntimeError("Figure manifest verification failed: " + str(report["errors"]))
    return manifest


# =============================================================================
# Independent verification: recompute every figure value from raw CSV
# =============================================================================


def verify_manifest(results_dir: Path, manifest_path: Path | None = None, *, pattern: str = "*.csv") -> dict[str, Any]:
    mp = manifest_path or (results_dir / "paper_figures_manifest.json")
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    pattern = manifest.get("pattern") or pattern
    data = load_results(results_dir, pattern)
    figs = manifest.get("figures", {})
    errors: list[str] = []
    checked = 0

    def eq(actual: Any, expected: Any, label: str, tol: float = 1e-6) -> None:
        nonlocal checked
        checked += 1
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            if abs(float(actual) - float(expected)) > tol:
                errors.append(f"{label}: actual={actual}, expected={expected}")
        elif isinstance(expected, list) and isinstance(actual, list):
            if len(actual) != len(expected):
                errors.append(f"{label}: length {len(actual)} != {len(expected)}")
            else:
                for i, (a, e) in enumerate(zip(actual, expected)):
                    eq(a, e, f"{label}[{i}]", tol)
        elif actual != expected:
            errors.append(f"{label}: mismatch")

    if "fig1" in figs and main_rows(data):
        agg = aggregate_policies(main_rows(data), POLICY_ORDER)
        m = figs["fig1"]["data"]
        eq([100 * agg[p]["success_mean"] for p in POLICY_ORDER], m["success_rate"], "fig1.success_rate")
        eq([100 * agg[p]["success_std"] for p in POLICY_ORDER], m["success_std"], "fig1.success_std")
        eq([100 * agg[p]["first_pass_rate_mean"] for p in POLICY_ORDER], m["first_pass_rate"], "fig1.first_pass_rate")
        eq([100 * agg[p]["first_pass_rate_std"] for p in POLICY_ORDER], m["first_pass_std"], "fig1.first_pass_std")

    if "fig2" in figs and main_rows(data):
        rows = main_rows(data)
        m = figs["fig2"]["data"]
        for level in ("easy", "medium", "hard"):
            for p in POLICY_ORDER:
                vals = sorted(_f(r, "makespan_sec") for r in rows if r["policy"] == p and str(r.get("case_level")) == level)
                eq(vals, m.get(level, {}).get(p, []), f"fig2.{level}.{p}")

    if "fig3" in figs and main_rows(data):
        agg = aggregate_policies(main_rows(data), POLICY_ORDER)
        m = figs["fig3"]["data"]
        eq([agg[p]["uncached_prompt_tokens_mean"] / 1000 for p in POLICY_ORDER], m["uncached_prompt_tokens_k"], "fig3.uncached")
        eq([agg[p]["cached_tokens_mean"] / 1000 for p in POLICY_ORDER], m["cached_tokens_k"], "fig3.cached")
        eq([agg[p]["completion_tokens_mean"] / 1000 for p in POLICY_ORDER], m["completion_tokens_k"], "fig3.output")

    if "fig4" in figs and main_rows(data):
        agg = aggregate_policies(main_rows(data), POLICY_ORDER)
        m = figs["fig4"]["data"]
        s1, jain = [], []
        for p in POLICY_ORDER:
            a = agg[p]
            t = a["coder1_busy_sec_mean"] + a["coder2_busy_sec_mean"]
            s1.append(100 * a["coder1_busy_sec_mean"] / t if t > 0 else 50.0)
            jain.append(a["jain_coder_mean"])
        eq(s1, m["coder1_share_pct"], "fig4.coder1_share")
        eq([100 - v for v in s1], m["coder2_share_pct"], "fig4.coder2_share")
        eq(jain, m["jain_coder"], "fig4.jain")

    if "fig5" in figs and all(policy_stats(v).get("n") for v in ablation_rows(data).values()):
        ab = {p: policy_stats(rows) for p, rows in ablation_rows(data).items()}
        m = figs["fig5"]["data"]
        eq([100 * ab[p]["success_mean"] for p in ABLATION_ORDER], m["success_rate"], "fig5.success_rate")
        eq([100 * ab[p]["success_std"] for p in ABLATION_ORDER], m["success_std"], "fig5.success_std")
        eq([ab[p]["makespan_sec_mean"] for p in ABLATION_ORDER], m["makespan_sec"], "fig5.makespan")
        eq([ab[p]["makespan_sec_std"] for p in ABLATION_ORDER], m["makespan_std"], "fig5.makespan_std")

    if "fig6" in figs:
        sens = sensitivity_rows(data)
        m = figs["fig6"]["data"]
        for key, prefix in (("theta", "theta="), ("w_load", "w_load=")):
            if key not in m:
                continue
            tags = sorted([t for t in sens if t.startswith(prefix)], key=lambda x: float(x.split("=")[1]))
            eq([float(t.split("=")[1]) for t in tags], m[key]["values"], f"fig6.{key}.values")
            eq([100 * policy_stats(sens[t])["success_mean"] for t in tags], m[key]["success_rate"], f"fig6.{key}.success")
            eq([policy_stats(sens[t])["makespan_sec_mean"] for t in tags], m[key]["makespan_sec"], f"fig6.{key}.makespan")

    if "fig7" in figs:
        gantt = data["hitl_gantt"]
        summary = {str(r.get("mode")): r for r in data["hitl_summary"]}
        m = figs["fig7"]["data"]
        for mode, payload in m.items():
            rows = [r for r in gantt if str(r.get("mode")) == mode]
            rebuilt = [
                {"node_id": r["node_id"], "phase": r.get("phase"), "start_sec": _f(r, "start_sec"), "duration_sec": _f(r, "duration_sec")}
                for r in rows
            ]
            eq(payload["bars"], rebuilt, f"fig7.{mode}.bars")
            eq(payload["recovery_saving_pct"], summary.get(mode, {}).get("recovery_saving_pct"), f"fig7.{mode}.saving")

    return {"ok": not errors, "checked": checked, "total": checked + len(errors), "errors": errors, "generated_figures": sorted(figs.keys())}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Generate thesis figures (7 PNG+PDF) and Tables 1-4 from raw CSVs")
    p.add_argument("--results-dir", default=str(BENCH_DIR / "results"))
    p.add_argument("--pattern", default="*.csv", help="Glob for raw run CSVs")
    p.add_argument("--verify", action="store_true", help="Recompute all plotted values from CSV and assert consistency")
    p.add_argument("--verify-only", action="store_true", help="Only run verification against existing manifest")
    args = p.parse_args(argv)
    results_dir = Path(args.results_dir)
    if args.verify_only:
        report = verify_manifest(results_dir)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    generate_all(results_dir=results_dir, pattern=args.pattern, verify=args.verify)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
