#!/usr/bin/env python3

from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import wilcoxon

CSV = Path(
    "results/tas_upf_reliability_short_v1/runs.csv"
)

BOOTSTRAP_SAMPLES = 200_000
SEED = 20260824


# ============================================================
# Load and validate
# ============================================================

df = pd.read_csv(CSV)

required = {
    "mode",
    "rep",
    "critical_sent",
    "critical_rx",
    "critical_loss_pct",
    "critical_deadline_miss_pct",
    "critical_temporal_failure_pct",
    "critical_excess_p99_us",
}

missing = required - set(df.columns)

if missing:
    raise SystemExit(
        f"Missing columns: {sorted(missing)}"
    )

if len(df) != 20:
    print(
        f"[WARN] Expected 20 physical runs, found {len(df)}."
    )

counts = df.groupby("mode").size()

print("============================================================")
print("RELIABILITY-ORIENTED TAS CASE")
print("============================================================")
print(f"CSV                  : {CSV}")
print(f"Physical runs        : {len(df)}")
print(f"Passthrough runs     : {counts.get('passthrough', 0)}")
print(f"TAS runs             : {counts.get('tas', 0)}")


# ============================================================
# Pair runs by repetition
# ============================================================

metrics = [
    "critical_loss_pct",
    "critical_deadline_miss_pct",
    "critical_temporal_failure_pct",
    "critical_excess_p99_us",
]

paired = {}

for metric in metrics:
    p = df.pivot(
        index="rep",
        columns="mode",
        values=metric,
    )

    p = p.dropna(
        subset=["passthrough", "tas"]
    ).sort_index()

    paired[metric] = p

n_pairs = len(
    paired["critical_loss_pct"]
)

print(f"Complete pairs        : {n_pairs}")
print()


# ============================================================
# Aggregate packet accounting
# ============================================================

agg = (
    df.groupby("mode")[
        ["critical_sent", "critical_rx"]
    ]
    .sum()
)

print("=== CRITICAL PACKET ACCOUNTING ===")

for mode in ["passthrough", "tas"]:
    sent = int(
        agg.loc[mode, "critical_sent"]
    )

    rx = int(
        agg.loc[mode, "critical_rx"]
    )

    lost = sent - rx

    print(
        f"{mode:12s}: "
        f"sent={sent:6d}  "
        f"received={rx:6d}  "
        f"lost={lost:5d}"
    )

print()


# ============================================================
# Mean metrics
# ============================================================

means = (
    df.groupby("mode")[metrics]
    .mean()
)

stds = (
    df.groupby("mode")[metrics]
    .std()
)

print("=== MEAN RESULTS ===")

for metric in metrics:
    p = means.loc["passthrough", metric]
    t = means.loc["tas", metric]

    print(
        f"{metric:38s}"
        f" PASS={p:10.4f}"
        f" TAS={t:10.4f}"
        f" DELTA={t-p:+10.4f}"
    )

print()


# ============================================================
# Main endpoint: critical packet loss
# ============================================================

loss = paired["critical_loss_pct"]

pass_loss = loss["passthrough"].to_numpy(
    dtype=float
)

tas_loss = loss["tas"].to_numpy(
    dtype=float
)

delta_loss = tas_loss - pass_loss

mean_pass = float(
    np.mean(pass_loss)
)

mean_tas = float(
    np.mean(tas_loss)
)

mean_delta = float(
    np.mean(delta_loss)
)

median_delta = float(
    np.median(delta_loss)
)

relative_reduction = (
    (mean_pass - mean_tas)
    / mean_pass
    * 100.0
)

wins = int(
    np.sum(delta_loss < 0)
)

ties = int(
    np.sum(
        np.isclose(delta_loss, 0.0)
    )
)

losses = int(
    np.sum(delta_loss > 0)
)


# ============================================================
# Paired bootstrap CI for mean delta
# ============================================================

rng = np.random.default_rng(SEED)

boot = np.empty(
    BOOTSTRAP_SAMPLES,
    dtype=float,
)

n = len(delta_loss)

for i in range(BOOTSTRAP_SAMPLES):
    sample = rng.choice(
        delta_loss,
        size=n,
        replace=True,
    )

    boot[i] = np.mean(sample)

ci_low, ci_high = np.percentile(
    boot,
    [2.5, 97.5],
)


# ============================================================
# Wilcoxon paired test
# ============================================================

w_two = wilcoxon(
    tas_loss,
    pass_loss,
    alternative="two-sided",
    zero_method="wilcox",
    method="auto",
)

w_less = wilcoxon(
    tas_loss,
    pass_loss,
    alternative="less",
    zero_method="wilcox",
    method="auto",
)


print("=== PRIMARY RESULT: CRITICAL PACKET LOSS ===")
print(f"Passthrough mean           : {mean_pass:.4f} %")
print(f"TAS mean                   : {mean_tas:.4f} %")
print(f"Mean paired delta          : {mean_delta:+.4f} pp")
print(f"Median paired delta        : {median_delta:+.4f} pp")
print(
    f"Relative loss reduction    : "
    f"{relative_reduction:.2f} %"
)

print(
    f"TAS better / tie / worse  : "
    f"{wins}/{ties}/{losses}"
)

print(
    f"Bootstrap 95% CI delta     : "
    f"[{ci_low:+.4f}, {ci_high:+.4f}] pp"
)

print(
    f"Wilcoxon two-sided         : "
    f"W={w_two.statistic:.4f}, "
    f"p={w_two.pvalue:.6f}"
)

print(
    f"Wilcoxon one-sided TAS<PASS: "
    f"W={w_less.statistic:.4f}, "
    f"p={w_less.pvalue:.6f}"
)

print()


# ============================================================
# Per-pair loss
# ============================================================

print("=== PAIRED CRITICAL LOSS ===")
print(
    f"{'rep':>4s} "
    f"{'PASS (%)':>10s} "
    f"{'TAS (%)':>10s} "
    f"{'DELTA (pp)':>12s}"
)

for rep, row in loss.iterrows():
    p = row["passthrough"]
    t = row["tas"]
    d = t - p

    print(
        f"{int(rep):4d} "
        f"{p:10.4f} "
        f"{t:10.4f} "
        f"{d:+12.4f}"
    )

print()


# ============================================================
# Deadline and temporal failure
# ============================================================

for metric, title in [
    (
        "critical_deadline_miss_pct",
        "RELATIVE DEADLINE MISS",
    ),
    (
        "critical_temporal_failure_pct",
        "TEMPORAL FAILURE",
    ),
]:

    p = paired[metric]

    a = p["passthrough"].to_numpy(
        dtype=float
    )

    b = p["tas"].to_numpy(
        dtype=float
    )

    d = b - a

    print(f"=== {title} ===")

    print(
        f"Passthrough mean           : "
        f"{np.mean(a):.4f} %"
    )

    print(
        f"TAS mean                   : "
        f"{np.mean(b):.4f} %"
    )

    print(
        f"Mean paired delta          : "
        f"{np.mean(d):+.4f} pp"
    )

    print(
        f"TAS better / tie / worse  : "
        f"{np.sum(d < 0)}/"
        f"{np.sum(np.isclose(d,0))}/"
        f"{np.sum(d > 0)}"
    )

    print()


# ============================================================
# Gate-induced waiting
# ============================================================

p99 = paired[
    "critical_excess_p99_us"
]

pass_p99 = p99[
    "passthrough"
].to_numpy(dtype=float)

tas_p99 = p99[
    "tas"
].to_numpy(dtype=float)

delta_p99 = (
    tas_p99 - pass_p99
)

print("=== P99 EXCESS LATENCY / SCHEDULING COST ===")

print(
    f"Passthrough mean P99       : "
    f"{np.mean(pass_p99):.3f} us"
)

print(
    f"TAS mean P99               : "
    f"{np.mean(tas_p99):.3f} us"
)

print(
    f"Mean TAS-PASS difference   : "
    f"{np.mean(delta_p99):+.3f} us"
)

print(
    "Configured closed interval : "
    "875 us "
    "(1000-us cycle - 125-us critical window)"
)

print()


# ============================================================
# Compact paper-ready numerical summary
# ============================================================

print("============================================================")
print("COMPACT NUMERICAL SUMMARY")
print("============================================================")

print(
    f"Critical loss: "
    f"{mean_pass:.3f}% -> {mean_tas:.3f}% "
    f"(delta={mean_delta:+.3f} pp; "
    f"relative reduction={relative_reduction:.1f}%)."
)

print(
    f"TAS achieved lower loss in "
    f"{wins}/{n_pairs} paired repetitions, "
    f"with {ties} tie(s) and {losses} worse case(s)."
)

print(
    f"Paired bootstrap 95% CI for delta: "
    f"[{ci_low:+.3f}, {ci_high:+.3f}] pp."
)

print(
    f"Wilcoxon paired two-sided: "
    f"p={w_two.pvalue:.4f}."
)

deadline_pass = means.loc[
    "passthrough",
    "critical_deadline_miss_pct"
]

deadline_tas = means.loc[
    "tas",
    "critical_deadline_miss_pct"
]

print(
    f"Relative deadline misses: "
    f"{deadline_pass:.3f}% vs "
    f"{deadline_tas:.3f}%."
)

print(
    f"Mean excess-latency P99: "
    f"{np.mean(pass_p99):.1f} us vs "
    f"{np.mean(tas_p99):.1f} us."
)
