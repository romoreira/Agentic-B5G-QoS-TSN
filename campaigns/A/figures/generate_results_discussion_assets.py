#!/usr/bin/env python3
"""
TAS-UPF — Results & Discussion asset generator (v5)

Reads the two frozen experimental roots:
  <repo>/results/reviewer_campaigns_paper_v4
  <repo>/results/tas_upf_deadline_campaign_v1

Writes, by default, next to this script:
  fig_outputs/*.pdf and *.png
  tab_outputs/*.csv
  tab_outputs/notes_results_discussion.txt
  tab_outputs/manifest.json

Design goals:
- no plot titles (captions belong to the paper);
- axis labels >= 16 pt and tick labels >= 15 pt;
- vector PDF with embedded TrueType text;
- compact ACM-like visual grammar;
- heterogeneous plot forms chosen for the phenomenon being shown;
- TAS is always rendered uppercase;
- statistical tables use non-parametric tests when appropriate and Holm correction.

Usage (repository root; raw results under results/):
  python3 campaigns/A/figures/generate_results_discussion_assets.py

Optional:
  python3 campaigns/A/figures/generate_results_discussion_assets.py \
      --repo-root . --output-root /tmp/campaignA-figures
"""

from __future__ import annotations

import argparse
import json
import math
import re
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import ScalarFormatter

try:
    from scipy.stats import wilcoxon, kruskal, spearmanr, linregress
    SCIPY_OK = True
except Exception:
    SCIPY_OK = False

# --------------------------------------------------------------------------------------
# Visual system
# --------------------------------------------------------------------------------------
BLUE = "#2F6B9A"
ORANGE = "#D9782D"
GREEN = "#3A8F7B"
RED = "#A94B4B"
DARK = "#252525"
MID = "#707070"
LIGHT = "#D9D9D9"
VERY_LIGHT = "#F2F2F2"
OVERLOAD_BG = "#F7E8E5"
CAPACITY_BG = "#EEF1F3"

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["Times New Roman", "Times", "DejaVu Serif"],
    "font.size": 15,
    "axes.labelsize": 16,
    "xtick.labelsize": 15,
    "ytick.labelsize": 15,
    "legend.fontsize": 13,
    "figure.dpi": 170,
    "savefig.dpi": 320,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.linewidth": 1.0,
    "axes.grid": False,
    "lines.linewidth": 1.9,
    "lines.markersize": 7.0,
    "errorbar.capsize": 4,
})

T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
    7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179,
    13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101,
    19: 2.093, 20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064,
    25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}

PAPER_EXPECTED = [
    "scheduler", "hyperperiod", "packet_size", "queue_size",
    "load", "scalability", "gate_allocation", "traffic_model"
]
DEADLINE_EXPECTED = [
    "e2e_reference", "deadline_hyperperiod", "deadline_load",
    "deadline_traffic", "deadline_scalability"
]

MODE_DISPLAY = {
    "passthrough": "Passthrough",
    "drain": "Drain",
    "strict": "Strict",
    "tas": "TAS",
}


def style_axis(ax, *, grid="y"):
    """Compact paper axis with deliberately subtle guides."""
    ax.tick_params(direction="out", length=4.5, width=0.9)
    if grid == "y":
        ax.grid(axis="y", color=LIGHT, linestyle="--", linewidth=0.65, alpha=0.55, zorder=0)
    elif grid == "x":
        ax.grid(axis="x", color=LIGHT, linestyle="--", linewidth=0.65, alpha=0.55, zorder=0)
    elif grid == "both":
        ax.grid(color=LIGHT, linestyle="--", linewidth=0.65, alpha=0.50, zorder=0)


def display_text(s: str) -> str:
    s = str(s).replace("_", " ")
    s = re.sub(r"\btas\b", "TAS", s, flags=re.IGNORECASE)
    s = re.sub(r"\bcbr\b", "CBR", s, flags=re.IGNORECASE)
    s = re.sub(r"\bonoff\b", "ON/OFF", s, flags=re.IGNORECASE)
    return s


# --------------------------------------------------------------------------------------
# Data utilities
# --------------------------------------------------------------------------------------
def ci95(values) -> float:
    x = np.asarray([v for v in values if pd.notna(v)], dtype=float)
    n = len(x)
    if n <= 1:
        return 0.0
    s = np.std(x, ddof=1)
    t = T95.get(n - 1, 1.96)
    return float(t * s / math.sqrt(n))


def summarize(values) -> Dict[str, float]:
    x = np.asarray([v for v in values if pd.notna(v)], dtype=float)
    if len(x) == 0:
        return {
            "n": 0, "mean": np.nan, "std": np.nan, "ci95": np.nan,
            "median": np.nan, "q1": np.nan, "q3": np.nan,
            "min": np.nan, "max": np.nan,
        }
    return {
        "n": int(len(x)),
        "mean": float(np.mean(x)),
        "std": float(np.std(x, ddof=1)) if len(x) > 1 else 0.0,
        "ci95": ci95(x),
        "median": float(np.median(x)),
        "q1": float(np.quantile(x, 0.25)),
        "q3": float(np.quantile(x, 0.75)),
        "min": float(np.min(x)),
        "max": float(np.max(x)),
    }


def ensure_dir(p: Path):
    p.mkdir(parents=True, exist_ok=True)


def latest_campaign_dir(root: Path, prefix: str) -> Path:
    candidates = [
        p for p in root.glob(f"{prefix}_*")
        if p.is_dir() and (p / "runs.csv").exists()
    ]
    if not candidates:
        raise FileNotFoundError(f"No campaign directory for prefix={prefix} under {root}")
    return max(candidates, key=lambda p: p.stat().st_mtime)


def save_figure(fig, out_base: Path):
    fig.savefig(out_base.with_suffix(".pdf"), bbox_inches="tight", pad_inches=0.025)
    fig.savefig(out_base.with_suffix(".png"), bbox_inches="tight", pad_inches=0.025)
    plt.close(fig)


def parse_numeric_tokens(label: str) -> List[int]:
    return [int(x) for x in re.findall(r"\d+", str(label))]


def load_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


def numericize(df: pd.DataFrame, protected=None) -> pd.DataFrame:
    if protected is None:
        protected = set()
    for c in df.columns:
        if c in protected:
            continue
        converted = pd.to_numeric(df[c], errors="coerce")
        # Only replace if conversion preserved at least one real observation.
        if converted.notna().sum() > 0:
            df[c] = converted
    return df


def aggregate_paper_campaign(campaign_dir: Path) -> Dict[str, pd.DataFrame]:
    runs = load_csv(campaign_dir / "runs.csv")
    slices = load_csv(campaign_dir / "slices.csv")

    protected = {"run_id", "campaign", "label", "mode", "traffic_model", "slice"}
    runs = numericize(runs, protected)
    slices = numericize(slices, protected)

    if runs.empty:
        return {"runs": runs, "slices": slices, "agg": pd.DataFrame()}

    agg = runs.copy()

    if not slices.empty and "run_id" in slices.columns:
        g = slices.groupby("run_id", dropna=False)
        keys = list(g.groups.keys())
        aux = pd.DataFrame({"run_id": keys})

        def attach(name, source, op):
            if source not in slices.columns:
                return
            s = getattr(g[source], op)().reindex(keys)
            aux[name] = s.values

        attach("latency_mean_us", "latency_avg_us", "mean")
        attach("latency_jitter_mean_us", "latency_jitter_us", "mean")
        attach("latency_max_us", "latency_max_us", "max")
        attach("hold_mean_us", "tas_hold_mean_us", "mean")
        attach("hold_max_us", "tas_hold_max_us", "max")
        attach("peak_q_mean", "tas_peak_occupancy", "mean")
        attach("peak_q_max", "tas_peak_occupancy", "max")
        attach("queue_full_drops_sum", "tas_dropped_full", "sum")
        attach("late_drops_sum", "tas_dropped_late", "sum")
        attach("target_mbps_total", "target_mbps", "sum")

        agg = agg.merge(aux, on="run_id", how="left")

        if {"latency_tx_packets", "latency_rx_packets"}.issubset(slices.columns):
            txrx = g[["latency_tx_packets", "latency_rx_packets"]].sum().reset_index()
            txrx["probe_delivery_ratio"] = (
                txrx["latency_rx_packets"] /
                txrx["latency_tx_packets"].replace(0, np.nan)
            )
            agg = agg.merge(txrx[["run_id", "probe_delivery_ratio"]], on="run_id", how="left")

    return agg_bundle(runs, slices, agg)


def agg_bundle(runs, slices, agg):
    return {"runs": runs, "slices": slices, "agg": agg}


def load_deadline_campaign(campaign_dir: Path) -> pd.DataFrame:
    runs = load_csv(campaign_dir / "runs.csv")
    protected = {"run_id", "campaign", "label", "mode", "traffic_model"}
    return numericize(runs, protected)


# --------------------------------------------------------------------------------------
# Statistical helpers
# --------------------------------------------------------------------------------------
def paired_wilcoxon(df: pd.DataFrame, group_col: str, baseline: str, other: str, value_col: str) -> Tuple[float, float]:
    if not SCIPY_OK or df.empty or value_col not in df.columns or "repetition" not in df.columns:
        return np.nan, np.nan
    base = df[df[group_col] == baseline][["repetition", value_col]].rename(columns={value_col: "base"})
    cur = df[df[group_col] == other][["repetition", value_col]].rename(columns={value_col: "cur"})
    m = base.merge(cur, on="repetition", how="inner").dropna()
    if len(m) < 3:
        return np.nan, np.nan
    try:
        stat, p = wilcoxon(m["cur"], m["base"], alternative="two-sided", zero_method="wilcox")
        return float(stat), float(p)
    except Exception:
        return np.nan, np.nan


def kruskal_test(df: pd.DataFrame, group_col: str, value_col: str):
    if not SCIPY_OK or df.empty or value_col not in df.columns:
        return np.nan, np.nan, np.nan
    groups = []
    n_total = 0
    for _, g in df.groupby(group_col):
        x = g[value_col].dropna().astype(float).values
        if len(x):
            groups.append(x)
            n_total += len(x)
    k = len(groups)
    if k < 2:
        return np.nan, np.nan, np.nan
    try:
        stat, p = kruskal(*groups)
        eps2 = (stat - k + 1) / (n_total - k) if n_total > k else np.nan
        return float(stat), float(p), float(eps2)
    except Exception:
        return np.nan, np.nan, np.nan


def spearman_test(x, y):
    if not SCIPY_OK:
        return np.nan, np.nan
    m = pd.DataFrame({
        "x": pd.to_numeric(pd.Series(x), errors="coerce"),
        "y": pd.to_numeric(pd.Series(y), errors="coerce"),
    }).dropna()
    if len(m) < 3:
        return np.nan, np.nan
    try:
        rho, p = spearmanr(m["x"], m["y"])
        return float(rho), float(p)
    except Exception:
        return np.nan, np.nan


def regression(x, y):
    m = pd.DataFrame({
        "x": pd.to_numeric(pd.Series(x), errors="coerce"),
        "y": pd.to_numeric(pd.Series(y), errors="coerce"),
    }).dropna()
    if len(m) < 3:
        return {"slope": np.nan, "intercept": np.nan, "r2": np.nan, "p": np.nan}
    if SCIPY_OK:
        r = linregress(m["x"], m["y"])
        return {
            "slope": float(r.slope),
            "intercept": float(r.intercept),
            "r2": float(r.rvalue ** 2),
            "p": float(r.pvalue),
        }
    slope, intercept = np.polyfit(m["x"], m["y"], 1)
    pred = slope * m["x"] + intercept
    ss_res = float(np.sum((m["y"] - pred) ** 2))
    ss_tot = float(np.sum((m["y"] - np.mean(m["y"])) ** 2))
    return {
        "slope": float(slope),
        "intercept": float(intercept),
        "r2": 1.0 - ss_res / ss_tot if ss_tot else np.nan,
        "p": np.nan,
    }


def holm_adjust(p_values):
    p = np.asarray(p_values, dtype=float)
    out = np.full(len(p), np.nan)
    valid = np.where(np.isfinite(p))[0]
    if len(valid) == 0:
        return out
    order = valid[np.argsort(p[valid])]
    m = len(order)
    running = 0.0
    for rank, idx in enumerate(order):
        adj = min(1.0, (m - rank) * p[idx])
        running = max(running, adj)
        out[idx] = running
    return out


# --------------------------------------------------------------------------------------
# Figure 1 — scheduler E2E latency, dot + 95% CI
# --------------------------------------------------------------------------------------
def fig01_scheduler_latency(agg: pd.DataFrame, out: Path):
    order = ["passthrough", "drain", "strict", "tas"]
    rows = []
    for mode in order:
        g = agg[agg["mode"] == mode]
        if len(g):
            s = summarize(g["latency_mean_us"])
            rows.append((mode, s["mean"], s["ci95"]))

    labels = [MODE_DISPLAY[r[0]] for r in rows]
    means = np.array([r[1] for r in rows], dtype=float)
    cis = np.array([r[2] for r in rows], dtype=float)
    x = np.arange(len(labels))

    fig, ax = plt.subplots(figsize=(6.8, 4.15), constrained_layout=True)
    ax.errorbar(
        x, means, yerr=cis, fmt="o", color=BLUE, ecolor=BLUE,
        capsize=4.5, elinewidth=1.7, markeredgewidth=1.0, zorder=3,
    )
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_xlabel("Scheduler mode")
    ax.set_ylabel("Mean E2E latency (µs)")
    style_axis(ax, grid="y")

    # Deliberate margins so the first numeric annotation cannot collide with the y-axis.
    ax.set_xlim(-0.46, len(labels) - 0.62)
    span = max(1.0, float(means.max() - means.min()))
    ax.set_ylim(float(means.min() - max(22.0, 0.10 * span)),
                float(means.max() + max(24.0, 0.11 * span)))

    for i, (xi, yi) in enumerate(zip(x, means)):
        if i == 0:
            ax.annotate(f"{yi:.1f}", (xi, yi), xytext=(13, 8), textcoords="offset points",
                        ha="left", va="bottom", fontsize=13)
        else:
            ax.annotate(f"{yi:.1f}", (xi, yi), xytext=(0, 8), textcoords="offset points",
                        ha="center", va="bottom", fontsize=13)

    save_figure(fig, out / "fig01_scheduler_latency_ci")


# --------------------------------------------------------------------------------------
# Figure 2 — datapath processing overhead, compact grayscale bars + texture
# --------------------------------------------------------------------------------------
def fig02_scheduler_overhead(agg: pd.DataFrame, out: Path):
    order = ["passthrough", "drain", "strict", "tas"]
    rows = []
    base = agg[agg["mode"] == "passthrough"]["process_cycles_per_packet"].mean()

    for mode in order:
        g = agg[agg["mode"] == mode]
        if len(g):
            s = summarize(g["process_cycles_per_packet"])
            ratio = s["mean"] / base if pd.notna(base) and base else np.nan
            rows.append((mode, s["mean"], s["ci95"], ratio))

    labels = [MODE_DISPLAY[r[0]] for r in rows]
    means = [r[1] for r in rows]
    cis = [r[2] for r in rows]
    ratios = [r[3] for r in rows]
    x = np.arange(len(labels))

    face = ["#FFFFFF", "#EEEEEE", "#D9D9D9", "#BFBFBF"]
    hatch = ["", "///", "\\\\", "xx"]

    fig, ax = plt.subplots(figsize=(6.55, 4.05), constrained_layout=True)
    bars = ax.bar(
        x, means, width=0.46, color=face[:len(x)], edgecolor=DARK,
        linewidth=1.0, yerr=cis, error_kw=dict(ecolor=DARK, lw=1.2, capsize=3.5),
        zorder=3,
    )
    for b, h in zip(bars, hatch):
        b.set_hatch(h)

    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_xlabel("Scheduler mode")
    ax.set_ylabel("Process cycles / packet")
    style_axis(ax, grid="y")
    ax.set_ylim(0, max(means) * 1.20)

    for b, ratio in zip(bars, ratios):
        ax.annotate(
            f"{ratio:.2f}×", (b.get_x() + b.get_width()/2, b.get_height()),
            xytext=(0, 6), textcoords="offset points", ha="center", va="bottom", fontsize=12.5,
        )

    save_figure(fig, out / "fig02_scheduler_overhead_grayscale")


# --------------------------------------------------------------------------------------
# Figure 3 — parity plot: analytical gate-wait prediction vs measurement
# Replaces two visually overlapping time series.
# --------------------------------------------------------------------------------------
def fig03_hyperperiod_parity(hyper_df: pd.DataFrame, out: Path):
    rows = []
    for T in sorted(hyper_df["hyperperiod_us"].dropna().unique()):
        g = hyper_df[hyper_df["hyperperiod_us"] == T]
        s = summarize(g["hold_mean_us"])
        theory = 2 * float(T) / 9.0
        rel_err = 100.0 * (s["mean"] - theory) / theory if theory else np.nan
        rows.append((float(T), theory, s["mean"], s["ci95"], rel_err))

    if not rows:
        return

    T_vals = np.array([r[0] for r in rows])
    theory = np.array([r[1] for r in rows])
    measured = np.array([r[2] for r in rows])
    ci = np.array([r[3] for r in rows])
    rel_err = np.array([r[4] for r in rows])

    ss_res = float(np.sum((measured - theory) ** 2))
    ss_tot = float(np.sum((measured - measured.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else np.nan
    max_err = float(np.max(np.abs(rel_err)))

    fig, ax = plt.subplots(figsize=(6.8, 4.35), constrained_layout=True)
    x = np.arange(len(T_vals))
    bw = 0.54

    ax.bar(
        x, theory, width=bw, facecolor='white', edgecolor='0.35', hatch='///',
        linewidth=1.2, label='Analytical, 2T/9', zorder=2,
    )
    ax.errorbar(
        x, measured, yerr=ci, fmt='o', mfc='white', mec='#1f4e79', mew=1.6,
        color='#1f4e79', capsize=4, label='Measured', zorder=3,
    )

    ax.set_xticks(x)
    ax.set_xticklabels([str(int(v)) for v in T_vals])
    ax.set_xlabel('Hyperperiod T (µs)')
    ax.set_ylabel('Mean hold (µs)')
    ax.set_axisbelow(True)
    style_axis(ax, grid='y')
    
    # Mantendo o respiro no topo para o valor de 445.7 não encostar na borda
    ymax = max(np.max(theory), np.max(measured + ci))
    ax.set_ylim(0, ymax * 1.20) 
    
    ax.legend(frameon=False, loc='upper left')

    for xi, yi in zip(x, measured):
        ax.annotate(f'{yi:.1f}', (xi, yi), textcoords='offset points', xytext=(0, 8),
                    ha='center', fontsize=12)

    # Nova posição: X = 0.04 (alinhado à esquerda) e Y = 0.76 (abaixo da legenda)
    ax.text(
        0.04, 0.76, f'$R^2$={r2:.6f}\nmax. |relative error| = {max_err:.2f}%',
        transform=ax.transAxes, ha='left', va='top', fontsize=12.5,
        bbox=dict(boxstyle='round,pad=0.24', facecolor='white', edgecolor='0.80', alpha=0.96),
    )

    save_figure(fig, out / 'fig03_hyperperiod_parity')

def fig04_cross_layer_decomposition(scheduler_agg: pd.DataFrame, out: Path):
    base = scheduler_agg[scheduler_agg["mode"] == "passthrough"]
    tas = scheduler_agg[scheduler_agg["mode"] == "tas"]

    delta_e2e = float(tas["latency_mean_us"].mean() - base["latency_mean_us"].mean())
    tas_hold = float(tas["hold_mean_us"].mean())
    residual = delta_e2e - tas_hold

    # CI for the reported quantities, not for the residual difference.
    # delta CI uses conservative root-sum-square of independent group CIs.
    delta_ci = math.sqrt(ci95(base["latency_mean_us"])**2 + ci95(tas["latency_mean_us"])**2)
    hold_ci = ci95(tas["hold_mean_us"])

    y = np.array([1.0, 0.0])
    values = np.array([delta_e2e, tas_hold])
    errors = np.array([delta_ci, hold_ci])
    labels = ["Measured ΔE2E\n(TAS − passthrough)", "Internal TAS hold"]
    colors = [ORANGE, BLUE]
    markers = ["D", "o"]

    fig, ax = plt.subplots(figsize=(6.65, 3.55), constrained_layout=True)
    for yi, val, err, c, m in zip(y, values, errors, colors, markers):
        ax.hlines(yi, 0, val, color=LIGHT, linewidth=2.0, zorder=1)
        ax.errorbar(val, yi, xerr=err, fmt=m, color=c, mfc="white", mec=c,
                    mew=1.8, markersize=8, ecolor=c, elinewidth=1.3, capsize=3.5, zorder=3)
        ax.annotate(f"{val:.1f} µs", (val, yi), xytext=(8, 0), textcoords="offset points",
                    ha="left", va="center", fontsize=13)

    ax.set_yticks(y)
    ax.set_yticklabels(labels)
    ax.set_xlabel("Latency contribution (µs)")
    ax.set_xlim(0, max(values) * 1.22)
    ax.set_ylim(-0.55, 1.55)
    style_axis(ax, grid="x")

    ax.text(
        0.97, 0.12,
        f"Residual = ΔE2E − hold = {residual:.1f} µs",
        transform=ax.transAxes, ha="right", va="bottom", fontsize=12.5,
        bbox=dict(boxstyle="round,pad=0.28", facecolor="white", edgecolor=LIGHT, alpha=0.95),
    )

    save_figure(fig, out / "fig04_cross_layer_latency_decomposition")


# --------------------------------------------------------------------------------------
# Figure 5 — packet-size sensitivity, boxplots + actual run observations
# --------------------------------------------------------------------------------------
def fig05_packet_size_boxplot(agg: pd.DataFrame, out: Path):
    sizes = sorted([int(v) for v in agg["packet_size"].dropna().unique()])
    data = [agg[agg["packet_size"] == s]["hold_mean_us"].dropna().astype(float).values for s in sizes]

    fig, ax = plt.subplots(figsize=(6.6, 4.0), constrained_layout=True)
    bp = ax.boxplot(
        data, tick_labels=[str(s) for s in sizes], widths=0.48, patch_artist=True,
        showfliers=False,
        medianprops=dict(color=DARK, linewidth=1.5),
        whiskerprops=dict(color=MID, linewidth=1.1),
        capprops=dict(color=MID, linewidth=1.1),
        boxprops=dict(edgecolor=MID, linewidth=1.1),
    )
    for patch in bp["boxes"]:
        patch.set_facecolor(VERY_LIGHT)

    rng = np.random.default_rng(17)
    for i, vals in enumerate(data, start=1):
        jitter = rng.uniform(-0.085, 0.085, size=len(vals))
        ax.scatter(np.full(len(vals), i) + jitter, vals, s=24, color=BLUE,
                   alpha=0.72, edgecolors="white", linewidths=0.4, zorder=3)

    ax.set_xlabel("Packet size (bytes)")
    ax.set_ylabel("Mean TAS hold per run (µs)")
    style_axis(ax, grid="y")
    save_figure(fig, out / "fig05_packet_size_hold_boxplot")


# --------------------------------------------------------------------------------------
# Figure 6 — queue sizing, drops + peak occupancy, explicit zero markers
# --------------------------------------------------------------------------------------
def fig06_queue_size(agg: pd.DataFrame, out: Path):
    rows = []
    for q in sorted([int(v) for v in agg["queue_size"].dropna().unique()]):
        g = agg[agg["queue_size"] == q]
        rows.append((
            q,
            float(g["queue_full_drops_sum"].sum()),
            float(g["peak_q_max"].mean()),
        ))

    x = np.arange(len(rows))
    labels = [str(r[0]) for r in rows]
    drops = np.array([r[1] for r in rows], dtype=float)
    peakq = np.array([r[2] for r in rows], dtype=float)

    fig, ax1 = plt.subplots(figsize=(6.75, 4.15), constrained_layout=True)
    bars = ax1.bar(
        x, drops, width=0.44, color="#555555", edgecolor=DARK, linewidth=0.9,
        hatch="//", alpha=0.88, label="Queue-full drops", zorder=3,
    )
    ax1.set_yscale("symlog", linthresh=10, linscale=0.8)
    ax1.set_xlabel("Queue size (packets)")
    ax1.set_ylabel("Queue-full drops (symlog)", color=DARK)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels)
    ax1.tick_params(axis="y", colors=DARK)
    style_axis(ax1, grid="y")

    # Explicitly show that 1024/4096 are zero rather than missing bars.
    for xi, b, d in zip(x, bars, drops):
        if d == 0:
            ax1.plot(xi, 0, marker="o", mfc="white", mec=DARK, mew=1.2, ms=6, zorder=4)
            ax1.annotate("0", (xi, 0), xytext=(0, 8), textcoords="offset points",
                         ha="center", va="bottom", fontsize=12)
        else:
            ax1.annotate(f"{int(d):,}", (b.get_x()+b.get_width()/2, d),
                         xytext=(0, 5), textcoords="offset points",
                         ha="center", va="bottom", fontsize=11.5)

    ax2 = ax1.twinx()
    ax2.plot(x, peakq, marker="s", color=ORANGE, mfc="white", mec=ORANGE,
             mew=1.5, linestyle="--", linewidth=1.8, label="Peak occupancy")
    ax2.set_ylabel("Mean peak occupancy (packets)", color=ORANGE)
    ax2.tick_params(axis="y", colors=ORANGE)
    ax2.spines["right"].set_visible(True)
    ax2.spines["right"].set_color(ORANGE)

    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax1.legend(h1+h2, l1+l2, frameon=False, loc="center right", bbox_to_anchor=(0.98, 0.58))

    save_figure(fig, out / "fig06_queue_size_threshold")


# --------------------------------------------------------------------------------------
# Figure 7 — operating envelope: deadline misses vs overload losses
# NOTE: rho<=1 is labelled capacity-admissible/lossless, NOT deadline-admissible.
# --------------------------------------------------------------------------------------
def fig07_load_operating_region(deadline_df: pd.DataFrame, out: Path):
    g = deadline_df.groupby("capacity_fraction", as_index=False).agg({
        "deadline_miss_ratio": "mean",
        "trex_packet_loss_ratio": "mean",
    }).sort_values("capacity_fraction")

    x = g["capacity_fraction"].astype(float).values
    dmr_per_mille = 1000.0 * g["deadline_miss_ratio"].astype(float).values
    loss_pct = 100.0 * g["trex_packet_loss_ratio"].fillna(0).astype(float).values

    fig, ax1 = plt.subplots(figsize=(7.0, 4.25), constrained_layout=True)

    xmin, xmax = float(np.min(x)), float(np.max(x))
    ax1.axvspan(xmin, 1.0, facecolor=CAPACITY_BG, alpha=0.70, zorder=0)
    ax1.axvspan(1.0, xmax, facecolor=OVERLOAD_BG, alpha=0.70, zorder=0)
    ax1.axvline(1.0, color=MID, linestyle="--", linewidth=1.2, zorder=1)

    l1, = ax1.plot(
        x, dmr_per_mille, color=BLUE, marker="o", mfc="white", mec=BLUE,
        mew=1.5, linewidth=1.9, label="Deadline miss ratio", zorder=4,
    )
    ax1.set_xlabel("Offered load, ρ = aggregate rate / $R_{eff}$")
    ax1.set_ylabel("Deadline miss ratio (‰)", color=BLUE)
    ax1.tick_params(axis="y", colors=BLUE)
    ax1.spines["left"].set_color(BLUE)
    style_axis(ax1, grid="y")
    ax1.set_xlim(xmin - 0.025, xmax + 0.025)
    ax1.set_ylim(bottom=0)

    ax2 = ax1.twinx()
    l2, = ax2.plot(
        x, loss_pct, color=ORANGE, marker="^", mfc="white", mec=ORANGE,
        mew=1.5, linestyle="--", linewidth=1.8, label="Packet loss", zorder=5,
    )
    ax2.set_ylabel("TRex packet loss (%)", color=ORANGE)
    ax2.tick_params(axis="y", colors=ORANGE)
    ax2.spines["right"].set_visible(True)
    ax2.spines["right"].set_color(ORANGE)
    ax2.set_ylim(bottom=0)

    # Labels deliberately low in the panel to avoid covering the measurements.
    ax1.text(
        0.34, 0.055, "capacity-admissible\n(lossless) region",
        transform=ax1.transAxes, ha="center", va="bottom", fontsize=12.5, color=DARK,
    )
    ax1.text(
        0.875, 0.055, "overload",
        transform=ax1.transAxes, ha="center", va="bottom", fontsize=12.5, color=DARK,
    )
    ax1.annotate("$R_{eff}$", xy=(1.0, 0), xycoords=("data", "axes fraction"),
                 xytext=(5, 8), textcoords="offset points", fontsize=12.5, color=MID)

    ax1.legend([l1, l2], ["Deadline miss ratio", "TRex packet loss"],
               frameon=False, loc="upper left")

    save_figure(fig, out / "fig07_load_operating_region")


# --------------------------------------------------------------------------------------
# Figure 8 — traffic robustness, no misleading connecting line or secondary axis
# --------------------------------------------------------------------------------------
def fig08_traffic_model(deadline_df: pd.DataFrame, out: Path):
    order = ["cbr", "poisson", "onoff"]
    colors = [BLUE, ORANGE, GREEN]
    markers = ["o", "s", "D"]
    rows = []

    for model in order:
        g = deadline_df[deadline_df["traffic_model"] == model]
        if len(g):
            s = summarize(1000.0 * g["deadline_miss_ratio"].astype(float))
            jitter = float(g["e2e_jitter_mean_us"].mean())
            rows.append((model, s["mean"], s["ci95"], jitter))

    x = np.arange(len(rows))
    fig, ax = plt.subplots(figsize=(6.35, 4.0), constrained_layout=True)

    for xi, row, c, m in zip(x, rows, colors, markers):
        model, mean, ci, jitter = row
        ax.vlines(xi, 0, mean, color=c, linewidth=1.45, alpha=0.75, zorder=2)
        ax.errorbar(
            xi, mean, yerr=ci, fmt=m, color=c, mfc="white", mec=c,
            mew=1.7, markersize=8, ecolor=c, elinewidth=1.3, capsize=4, zorder=4,
        )
        ax.annotate(
            f"jitter={jitter:.1f} µs", (xi, mean), xytext=(0, 14),
            textcoords="offset points", ha="center", va="bottom", fontsize=11.5, color=c,
        )

    labels = ["CBR", "Poisson", "ON/OFF"][:len(rows)]
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_xlabel("Traffic model")
    ax.set_ylabel("Deadline miss ratio (‰)")
    ax.set_xlim(-0.55, len(rows)-0.45)
    ax.set_ylim(0, max(r[1] + r[2] for r in rows) * 1.35)
    style_axis(ax, grid="y")

    save_figure(fig, out / "fig08_traffic_model_robustness")


# --------------------------------------------------------------------------------------
# Figure 9 — scalability: processing cost + deadline fidelity, clearly color-coded axes
# --------------------------------------------------------------------------------------
def fig09_scalability(deadline_df: pd.DataFrame, out: Path):
    # Agregação por K com média, desvio-padrão e n
    g = deadline_df.groupby("k").agg(
        proc_mean=("process_cycles_per_packet", "mean"),
        proc_std=("process_cycles_per_packet", "std"),
        proc_n=("process_cycles_per_packet", "count"),
        dmr_mean=("deadline_miss_ratio", "mean"),
        dmr_std=("deadline_miss_ratio", "std"),
        dmr_n=("deadline_miss_ratio", "count"),
    ).reset_index().sort_values("k")

    x = g["k"].astype(float).values

    proc_mean = g["proc_mean"].astype(float).values
    proc_std = g["proc_std"].fillna(0).astype(float).values
    proc_n = g["proc_n"].astype(float).values

    dmr_mean = 1000.0 * g["dmr_mean"].astype(float).values
    dmr_std = 1000.0 * g["dmr_std"].fillna(0).astype(float).values
    dmr_n = g["dmr_n"].astype(float).values

    # IC95%
    proc_ci = 1.96 * proc_std / np.sqrt(proc_n)
    dmr_ci = 1.96 * dmr_std / np.sqrt(dmr_n)

    fig, ax1 = plt.subplots(figsize=(6.9, 4.25), constrained_layout=True)

    # Curva 1: custo computacional
    l1, = ax1.plot(
        x, proc_mean,
        marker="o",
        color=BLUE,
        mfc="white",
        mec=BLUE,
        mew=1.5,
        linewidth=1.9,
        label="Process cycles / packet",
        zorder=3,
    )
    ax1.fill_between(
        x,
        proc_mean - proc_ci,
        proc_mean + proc_ci,
        color=BLUE,
        alpha=0.16,
        linewidth=0,
        zorder=1,
    )

    ax1.set_xscale("log", base=2)
    ax1.set_xticks(x)
    ax1.get_xaxis().set_major_formatter(ScalarFormatter())
    ax1.set_xlabel("Number of active classes, K")
    ax1.set_ylabel("Process cycles / packet", color=BLUE)
    ax1.tick_params(axis="y", colors=BLUE)
    ax1.spines["left"].set_color(BLUE)
    style_axis(ax1, grid="y")

    # Curva 2: deadline miss ratio
    ax2 = ax1.twinx()
    l2, = ax2.plot(
        x, dmr_mean,
        marker="s",
        color=ORANGE,
        mfc="white",
        mec=ORANGE,
        mew=1.5,
        linestyle="--",
        linewidth=1.8,
        label="Deadline miss ratio",
        zorder=3,
    )
    ax2.fill_between(
        x,
        dmr_mean - dmr_ci,
        dmr_mean + dmr_ci,
        color=ORANGE,
        alpha=0.14,
        linewidth=0,
        zorder=1,
    )

    ax2.set_ylabel("Deadline miss ratio (‰)", color=ORANGE)
    ax2.tick_params(axis="y", colors=ORANGE)
    ax2.spines["right"].set_visible(True)
    ax2.spines["right"].set_color(ORANGE)
    ax2.set_ylim(bottom=0)

    ax1.legend(
        [l1, l2],
        ["Process cycles / packet", "Deadline miss ratio"],
        frameon=False,
        loc="upper left",
    )

    save_figure(fig, out / "fig09_scalability_cost_deadline")


# --------------------------------------------------------------------------------------
# Figure 10 — gate allocation heatmap
# --------------------------------------------------------------------------------------
def fig10_gate_allocation_heatmap(slices: pd.DataFrame, runs: pd.DataFrame, out: Path):
    if slices.empty or runs.empty:
        return
    if not {"run_id", "label"}.issubset(set(runs.columns)):
        return
    if not {"run_id", "qfi", "tas_hold_mean_us"}.issubset(set(slices.columns)):
        return

    merged = slices.merge(runs[["run_id", "label"]], on="run_id", how="left")
    pivot = merged.groupby(["label", "qfi"])["tas_hold_mean_us"].mean().unstack("qfi")
    if pivot.empty:
        return

    ordered_index = sorted(
        pivot.index.tolist(),
        key=lambda s: (len(parse_numeric_tokens(s)), parse_numeric_tokens(s), str(s))
    )
    pivot = pivot.loc[ordered_index]

    ylabels = [display_text(x) for x in pivot.index]
    fig_h = max(3.9, 0.50 * len(pivot.index) + 1.6)
    fig, ax = plt.subplots(figsize=(7.25, fig_h), constrained_layout=True)
    im = ax.imshow(pivot.values, aspect="auto", cmap="YlGnBu")

    ax.set_xticks(np.arange(len(pivot.columns)))
    ax.set_xticklabels([f"QFI {int(c)}" for c in pivot.columns])
    ax.set_yticks(np.arange(len(pivot.index)))
    ax.set_yticklabels(ylabels)
    ax.set_xlabel("Traffic class")
    ax.set_ylabel("Gate-allocation treatment")
    ax.grid(False)

    vmin = np.nanmin(pivot.values)
    vmax = np.nanmax(pivot.values)
    threshold = vmin + 0.58 * (vmax - vmin)
    for i in range(pivot.shape[0]):
        for j in range(pivot.shape[1]):
            val = pivot.iloc[i, j]
            if pd.notna(val):
                color = "white" if val >= threshold else DARK
                ax.text(j, i, f"{val:.1f}", ha="center", va="center", fontsize=11.5, color=color)

    cbar = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.025)
    cbar.set_label("Mean TAS hold (µs)", fontsize=16)
    cbar.ax.tick_params(labelsize=15)

    save_figure(fig, out / "fig10_gate_allocation_heatmap")


# --------------------------------------------------------------------------------------
# Figure 11 — candidate high-value insight: rare deadline events scale with gate-cycle frequency
# This is intentionally separate from Fig. 3: Fig. 3 is mean-behavior determinism;
# Fig. 11 is the rare-event/software-tail phenomenon.
# --------------------------------------------------------------------------------------
def fig11_deadline_cycle_frequency(deadline_hp: pd.DataFrame, out: Path):
    rows = []
    for T in sorted(deadline_hp["hyperperiod_us"].dropna().unique()):
        g = deadline_hp[deadline_hp["hyperperiod_us"] == T]
        dmr = 1000.0 * g["deadline_miss_ratio"].astype(float)
        rows.append((float(T), 1000.0/float(T), float(dmr.mean()), ci95(dmr)))

    df = pd.DataFrame(rows, columns=["T_us", "cycle_khz", "dmr_per_mille", "ci95"])
    reg = regression(df["cycle_khz"], df["dmr_per_mille"])
    xx = np.linspace(df["cycle_khz"].min()*0.92, df["cycle_khz"].max()*1.03, 100)
    yy = reg["slope"] * xx + reg["intercept"]

    fig, ax = plt.subplots(figsize=(6.25, 4.1), constrained_layout=True)
    ax.plot(xx, yy, color=MID, linestyle="--", linewidth=1.5, label="Linear fit")
    ax.errorbar(
        df["cycle_khz"], df["dmr_per_mille"], yerr=df["ci95"],
        fmt="o", color=RED, mfc="white", mec=RED, mew=1.7, markersize=8,
        ecolor=RED, elinewidth=1.25, capsize=4, label="Measured",
    )

    for _, r in df.iterrows():
        ax.annotate(f"T={int(r['T_us'])} µs", (r["cycle_khz"], r["dmr_per_mille"]),
                    xytext=(7, 5), textcoords="offset points", fontsize=11.5)

    ax.text(
        0.96, 0.10,
        f"$R^2$={reg['r2']:.5f}",
        transform=ax.transAxes, ha="right", va="bottom", fontsize=12.5,
        bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor=LIGHT, alpha=0.93),
    )
    ax.set_xlabel("Gate-cycle frequency, 1/T (kHz)")
    ax.set_ylabel("Deadline miss ratio (‰)")
    ax.set_ylim(bottom=0)
    style_axis(ax, grid="both")
    ax.legend(frameon=False, loc="upper left")

    save_figure(fig, out / "fig11_deadline_cycle_frequency")


# --------------------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------------------
def table01_scheduler_summary(agg: pd.DataFrame, out: Path):
    order = ["passthrough", "drain", "strict", "tas"]
    rows = []
    for mode in order:
        g = agg[agg["mode"] == mode]
        if len(g) == 0:
            continue

        e2e = summarize(g["latency_mean_us"])
        hold = summarize(g["hold_mean_us"])
        proc = summarize(g["process_cycles_per_packet"])
        task = summarize(g["task_cycles_per_released_packet"])
        _, p_e2e = (np.nan, np.nan)
        _, p_proc = (np.nan, np.nan)
        if mode != "passthrough":
            _, p_e2e = paired_wilcoxon(agg, "mode", "passthrough", mode, "latency_mean_us")
            _, p_proc = paired_wilcoxon(agg, "mode", "passthrough", mode, "process_cycles_per_packet")

        rows.append({
            "mode": MODE_DISPLAY[mode],
            "n_runs": len(g),
            "mean_e2e_us": e2e["mean"],
            "ci95_e2e_us": e2e["ci95"],
            "median_e2e_us": e2e["median"],
            "mean_hold_us": hold["mean"],
            "ci95_hold_us": hold["ci95"],
            "mean_process_cycles_per_packet": proc["mean"],
            "ci95_process_cycles_per_packet": proc["ci95"],
            "mean_task_cycles_per_release": task["mean"],
            "ci95_task_cycles_per_release": task["ci95"],
            "wilcoxon_e2e_vs_passthrough_p": p_e2e,
            "wilcoxon_process_vs_passthrough_p": p_proc,
        })

    df = pd.DataFrame(rows)
    pcols = ["wilcoxon_e2e_vs_passthrough_p", "wilcoxon_process_vs_passthrough_p"]
    flat = []
    locs = []
    for col in pcols:
        for i, val in enumerate(df[col]):
            if pd.notna(val):
                flat.append(val)
                locs.append((i, col))
    adj = holm_adjust(flat)
    for (i, col), p_adj in zip(locs, adj):
        df.loc[i, col.replace("_p", "_p_holm")] = p_adj

    df.to_csv(out / "table01_scheduler_summary.csv", index=False)


def table02_deadline_envelope(ddl: pd.DataFrame, out: Path):
    rows = []
    for rho in sorted(ddl["capacity_fraction"].dropna().unique()):
        g = ddl[ddl["capacity_fraction"] == rho]
        s_dmr = summarize(g["deadline_miss_ratio"])
        s_margin = summarize(g["deadline_worst_margin_us"])
        s_e2e = summarize(g["e2e_latency_max_us"])
        s_jit = summarize(g["e2e_jitter_mean_us"])
        s_loss = summarize(g["trex_packet_loss_ratio"])
        samples = int(g["deadline_samples_total"].sum()) if "deadline_samples_total" in g.columns else 0
        misses = int(g["deadline_misses_total"].sum()) if "deadline_misses_total" in g.columns else 0

        rows.append({
            "rho": rho,
            "n_runs": len(g),
            "deadline_samples": samples,
            "deadline_misses": misses,
            "deadline_miss_ratio_mean": s_dmr["mean"],
            "deadline_miss_ratio_per_mille": 1000.0 * s_dmr["mean"],
            "deadline_miss_ratio_ci95": s_dmr["ci95"],
            "deadline_conformance_pct": 100.0 * (1.0 - s_dmr["mean"]),
            "worst_margin_us_mean": s_margin["mean"],
            "worst_margin_us_min": s_margin["min"],
            "e2e_latency_max_us_mean": s_e2e["mean"],
            "e2e_latency_max_us_ci95": s_e2e["ci95"],
            "e2e_jitter_us_mean": s_jit["mean"],
            "packet_loss_pct_mean": 100.0 * s_loss["mean"],
            "packet_loss_ratio_ci95": s_loss["ci95"],
        })

    pd.DataFrame(rows).to_csv(out / "table02_deadline_operating_envelope.csv", index=False)


def table03_statistical_tests(paper_packet: pd.DataFrame,
                              paper_hyper: pd.DataFrame,
                              deadline_hp: pd.DataFrame,
                              deadline_load: pd.DataFrame,
                              deadline_traffic: pd.DataFrame,
                              deadline_scal: pd.DataFrame,
                              out: Path):
    rows = []

    # Kruskal-Wallis: packet size effect on mean hold.
    h, p, eps = kruskal_test(paper_packet, "packet_size", "hold_mean_us")
    rows.append({
        "analysis": "Packet size vs TAS mean hold",
        "test": "Kruskal-Wallis",
        "statistic": h,
        "effect_size": eps,
        "effect_name": "epsilon_squared",
        "p_raw": p,
        "notes": "Tests whether hold distributions differ across packet sizes.",
    })

    # Kruskal-Wallis: traffic-model effect on DMR.
    h, p, eps = kruskal_test(deadline_traffic, "traffic_model", "deadline_miss_ratio")
    rows.append({
        "analysis": "Traffic model vs deadline miss ratio",
        "test": "Kruskal-Wallis",
        "statistic": h,
        "effect_size": eps,
        "effect_name": "epsilon_squared",
        "p_raw": p,
        "notes": "CBR vs Poisson approximation vs ON/OFF.",
    })

    # Kruskal-Wallis: hyperperiod effect on DMR.
    h, p, eps = kruskal_test(deadline_hp, "hyperperiod_us", "deadline_miss_ratio")
    rows.append({
        "analysis": "Hyperperiod vs deadline miss ratio",
        "test": "Kruskal-Wallis",
        "statistic": h,
        "effect_size": eps,
        "effect_name": "epsilon_squared",
        "p_raw": p,
        "notes": "Tests whether DMR distributions differ across T.",
    })

    # Spearman: load does not need to be monotonic with DMR; this quantifies it.
    grouped_load = deadline_load.groupby("capacity_fraction", as_index=False)["deadline_miss_ratio"].mean()
    rho, p = spearman_test(grouped_load["capacity_fraction"], grouped_load["deadline_miss_ratio"])
    rows.append({
        "analysis": "Offered load vs deadline miss ratio",
        "test": "Spearman",
        "statistic": rho,
        "effect_size": rho,
        "effect_name": "rho",
        "p_raw": p,
        "notes": "Useful for distinguishing deadline tails from simple load saturation.",
    })

    grouped_scal = deadline_scal.groupby("k", as_index=False).agg({
        "process_cycles_per_packet": "mean",
        "deadline_miss_ratio": "mean",
    })
    rho, p = spearman_test(grouped_scal["k"], grouped_scal["process_cycles_per_packet"])
    rows.append({
        "analysis": "Number of classes K vs process cycles",
        "test": "Spearman",
        "statistic": rho,
        "effect_size": rho,
        "effect_name": "rho",
        "p_raw": p,
        "notes": "Monotonic scalability trend in datapath processing cost.",
    })

    rho, p = spearman_test(grouped_scal["k"], grouped_scal["deadline_miss_ratio"])
    rows.append({
        "analysis": "Number of classes K vs deadline miss ratio",
        "test": "Spearman",
        "statistic": rho,
        "effect_size": rho,
        "effect_name": "rho",
        "p_raw": p,
        "notes": "Quantifies whether deadline degradation is monotonic in K.",
    })

    # Descriptive regression: analytical mean hold vs measured mean hold.
    hp_means = paper_hyper.groupby("hyperperiod_us", as_index=False)["hold_mean_us"].mean()
    hp_means["theory"] = 2.0 * hp_means["hyperperiod_us"] / 9.0
    reg = regression(hp_means["theory"], hp_means["hold_mean_us"])
    rows.append({
        "analysis": "Analytical hold (2T/9) vs measured hold",
        "test": "Linear regression",
        "statistic": reg["r2"],
        "effect_size": reg["slope"],
        "effect_name": "slope",
        "p_raw": reg["p"],
        "notes": f"intercept={reg['intercept']:.6f}; statistic column reports R^2.",
    })

    # Rare-event law: DMR vs gate-cycle frequency 1/T.
    hp_dmr = deadline_hp.groupby("hyperperiod_us", as_index=False)["deadline_miss_ratio"].mean()
    hp_dmr["cycle_khz"] = 1000.0 / hp_dmr["hyperperiod_us"]
    hp_dmr["dmr_per_mille"] = 1000.0 * hp_dmr["deadline_miss_ratio"]
    reg = regression(hp_dmr["cycle_khz"], hp_dmr["dmr_per_mille"])
    rows.append({
        "analysis": "Gate-cycle frequency (1/T) vs deadline miss ratio",
        "test": "Linear regression",
        "statistic": reg["r2"],
        "effect_size": reg["slope"],
        "effect_name": "slope_per_mille_per_kHz",
        "p_raw": reg["p"],
        "notes": f"intercept={reg['intercept']:.6f}; statistic column reports R^2.",
    })

    df = pd.DataFrame(rows)
    df["p_holm"] = holm_adjust(df["p_raw"].values)
    df.to_csv(out / "table03_statistical_tests.csv", index=False)


# --------------------------------------------------------------------------------------
# Results-discussion notes, grounded in computed values
# --------------------------------------------------------------------------------------
def write_notes(path: Path,
                paper_data: Dict[str, Dict[str, pd.DataFrame]],
                deadline_data: Dict[str, pd.DataFrame]):
    sched = paper_data["scheduler"]["agg"]
    paper_hp = paper_data["hyperperiod"]["agg"]
    ddl_all = pd.concat([deadline_data[k] for k in DEADLINE_EXPECTED if not deadline_data[k].empty], ignore_index=True)
    ddl_load = deadline_data["deadline_load"]
    ddl_traffic = deadline_data["deadline_traffic"]
    ddl_scal = deadline_data["deadline_scalability"]
    ddl_hp = deadline_data["deadline_hyperperiod"]

    notes = []

    base = float(sched[sched["mode"] == "passthrough"]["latency_mean_us"].mean())
    tas_lat = float(sched[sched["mode"] == "tas"]["latency_mean_us"].mean())
    tas_hold = float(sched[sched["mode"] == "tas"]["hold_mean_us"].mean())
    delta = tas_lat - base
    residual = delta - tas_hold
    notes.append(
        f"1) Cross-layer causality. TAS increases mean E2E latency by {delta:.3f} µs relative to passthrough, "
        f"while the measured internal TAS hold is {tas_hold:.3f} µs. The residual is only {residual:.3f} µs. "
        f"This is the central evidence behind Fig. 4: the additional externally observed latency is almost entirely explained by deliberate gate holding."
    )

    hp = paper_hp.groupby("hyperperiod_us", as_index=False)["hold_mean_us"].mean()
    hp["theory"] = 2.0 * hp["hyperperiod_us"] / 9.0
    reg_hold = regression(hp["theory"], hp["hold_mean_us"])
    max_err = float(np.max(100.0*np.abs(hp["hold_mean_us"]-hp["theory"])/hp["theory"]))
    notes.append(
        f"2) Analytical agreement. Across the hyperperiod sweep, analytical 2T/9 and measured mean hold produce "
        f"R^2={reg_hold['r2']:.8f}, with maximum relative deviation {max_err:.3f}%. Fig. 3 uses a parity representation "
        f"because the two original curves were visually indistinguishable."
    )

    if "deadline_samples_total" in ddl_all.columns:
        samples = int(ddl_all["deadline_samples_total"].fillna(0).sum())
        misses = int(ddl_all["deadline_misses_total"].fillna(0).sum())
        dmr = misses / samples if samples else np.nan
        notes.append(
            f"3) Rare-event deadline behavior. Across deadline-instrumented runs, {samples:,} deadline samples produced "
            f"{misses:,} misses (aggregate DMR={dmr:.9f}; observed conformance={100*(1-dmr):.4f}%). This supports a "
            f"high-conformance software scheduling claim, not a universal hard-real-time guarantee."
        )

    load_group = ddl_load.groupby("capacity_fraction", as_index=False).agg({
        "deadline_miss_ratio": "mean", "trex_packet_loss_ratio": "mean"
    })
    rho_s, p_s = spearman_test(load_group["capacity_fraction"], load_group["deadline_miss_ratio"])
    notes.append(
        f"4) Capacity and deadline tails are distinct phenomena. Fig. 7 shades rho<=1 as a capacity-admissible/lossless "
        f"region, not as a deadline-admissible region. Deadline misses already occur at low rho, whereas substantial packet "
        f"loss emerges only in overload. The grouped Spearman association between rho and DMR is rho={rho_s:.3f} "
        f"(p={p_s:.4g}) when SciPy is available."
    )

    traffic_parts = []
    for model in ["cbr", "poisson", "onoff"]:
        g = ddl_traffic[ddl_traffic["traffic_model"] == model]
        if len(g):
            traffic_parts.append(f"{display_text(model)}={1000*g['deadline_miss_ratio'].mean():.3f}‰")
    notes.append(
        "5) Traffic robustness. Mean deadline miss ratios are " + ", ".join(traffic_parts) +
        ". Fig. 8 deliberately uses independent colored point/CI marks rather than a connecting line, because the traffic models are categorical rather than ordered."
    )

    scal = ddl_scal.groupby("k", as_index=False).agg({
        "process_cycles_per_packet": "mean", "deadline_miss_ratio": "mean"
    }).sort_values("k")
    proc_ratio = float(scal["process_cycles_per_packet"].iloc[-1] / scal["process_cycles_per_packet"].iloc[0])
    notes.append(
        f"6) Scalability. From K={int(scal['k'].iloc[0])} to K={int(scal['k'].iloc[-1])}, mean process cost changes by "
        f"approximately {proc_ratio:.3f}x. Fig. 9 presents computational cost and deadline fidelity on explicitly color-coded axes."
    )

    hp_dmr = ddl_hp.groupby("hyperperiod_us", as_index=False)["deadline_miss_ratio"].mean()
    hp_dmr["cycle_khz"] = 1000.0 / hp_dmr["hyperperiod_us"]
    hp_dmr["dmr_per_mille"] = 1000.0 * hp_dmr["deadline_miss_ratio"]
    reg_tail = regression(hp_dmr["cycle_khz"], hp_dmr["dmr_per_mille"])
    notes.append(
        f"7) Candidate high-value insight (Fig. 11). Deadline miss rate scales almost linearly with gate-cycle frequency "
        f"1/T (R^2={reg_tail['r2']:.6f}). This is scientifically distinct from Fig. 3: mean gate behavior follows the "
        f"analytical calendar, while rare software-tail events increase with how often gate cycles are executed. Keep Fig. 11 "
        f"if space permits; it strengthens the interpretation that rare misses are not explained by simple offered-load saturation."
    )

    notes.append(
        "8) Suggested Results & Discussion order: Fig. 1 scheduler E2E behavior -> Fig. 4 cross-layer latency decomposition -> "
        "Fig. 2 processing overhead -> Fig. 3 analytical/experimental agreement -> Fig. 10 gate allocation -> Fig. 5 packet-size "
        "robustness -> Fig. 6 queue threshold -> Fig. 7 capacity/overload envelope -> Fig. 8 traffic robustness -> Fig. 9 scalability. "
        "Use Fig. 11 as the closing mechanistic insight or move it to an extended discussion if the journal page budget is tight."
    )

    path.write_text("\n\n".join(notes) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[3])
    ap.add_argument("--output-root", type=Path, default=None,
                    help="Default: this directory; creates fig_outputs/ and tab_outputs/ there.")
    args = ap.parse_args()

    repo = args.repo_root.expanduser().resolve()
    out_root = args.output_root.expanduser().resolve() if args.output_root else Path(__file__).resolve().parent
    fig_dir = out_root / "fig_outputs"
    tab_dir = out_root / "tab_outputs"
    ensure_dir(fig_dir)
    ensure_dir(tab_dir)

    paper_root = repo / "results" / "reviewer_campaigns_paper_v4"
    deadline_root = repo / "results" / "tas_upf_deadline_campaign_v1"
    if not paper_root.exists():
        raise FileNotFoundError(f"Paper results root not found: {paper_root}")
    if not deadline_root.exists():
        raise FileNotFoundError(f"Deadline results root not found: {deadline_root}")

    paper_dirs = {name: latest_campaign_dir(paper_root, name) for name in PAPER_EXPECTED}
    deadline_dirs = {name: latest_campaign_dir(deadline_root, name) for name in DEADLINE_EXPECTED}

    paper_data = {name: aggregate_paper_campaign(d) for name, d in paper_dirs.items()}
    deadline_data = {name: load_deadline_campaign(d) for name, d in deadline_dirs.items()}

    # 10 core figures + 1 high-value candidate figure.
    fig01_scheduler_latency(paper_data["scheduler"]["agg"], fig_dir)
    fig02_scheduler_overhead(paper_data["scheduler"]["agg"], fig_dir)
    fig03_hyperperiod_parity(paper_data["hyperperiod"]["agg"], fig_dir)
    fig04_cross_layer_decomposition(paper_data["scheduler"]["agg"], fig_dir)
    fig05_packet_size_boxplot(paper_data["packet_size"]["agg"], fig_dir)
    fig06_queue_size(paper_data["queue_size"]["agg"], fig_dir)
    fig07_load_operating_region(deadline_data["deadline_load"], fig_dir)
    fig08_traffic_model(deadline_data["deadline_traffic"], fig_dir)
    fig09_scalability(deadline_data["deadline_scalability"], fig_dir)
    fig10_gate_allocation_heatmap(
        paper_data["gate_allocation"]["slices"],
        paper_data["gate_allocation"]["runs"],
        fig_dir,
    )
    fig11_deadline_cycle_frequency(deadline_data["deadline_hyperperiod"], fig_dir)

    table01_scheduler_summary(paper_data["scheduler"]["agg"], tab_dir)
    table02_deadline_envelope(deadline_data["deadline_load"], tab_dir)
    table03_statistical_tests(
        paper_data["packet_size"]["agg"],
        paper_data["hyperperiod"]["agg"],
        deadline_data["deadline_hyperperiod"],
        deadline_data["deadline_load"],
        deadline_data["deadline_traffic"],
        deadline_data["deadline_scalability"],
        tab_dir,
    )
    write_notes(tab_dir / "notes_results_discussion.txt", paper_data, deadline_data)

    manifest = {
        "repo_root": str(repo),
        "output_root": str(out_root),
        "paper_campaign_dirs": {k: str(v) for k, v in paper_dirs.items()},
        "deadline_campaign_dirs": {k: str(v) for k, v in deadline_dirs.items()},
        "figures": sorted(p.name for p in fig_dir.iterdir() if p.is_file()),
        "tables": sorted(p.name for p in tab_dir.iterdir() if p.is_file()),
        "scipy_available": SCIPY_OK,
        "note": "Fig. 11 is a candidate additional mechanistic figure; core set remains Figs. 1-10.",
    }
    (tab_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print("[OK] TAS-UPF Results & Discussion assets generated")
    print(f"[OK] figures: {fig_dir}")
    print(f"[OK] tables : {tab_dir}")
    print(f"[OK] scipy  : {SCIPY_OK}")
    print("[INFO] Core figures: 1-10; Fig. 11 is an optional high-value mechanistic figure.")


if __name__ == "__main__":
    main()
