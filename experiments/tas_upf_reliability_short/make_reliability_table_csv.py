#!/usr/bin/env python3

from pathlib import Path
import numpy as np
import pandas as pd
from scipy.stats import wilcoxon

INPUT = Path("results/tas_upf_reliability_short_v1/runs.csv")
OUTPUT = Path("results/tas_upf_reliability_short_v1/reliability_case_summary.csv")

BOOT = 200_000
SEED = 20260824

df = pd.read_csv(INPUT)

metrics = [
    (
        "Critical packet loss (%)",
        "critical_loss_pct",
        "pp",
    ),
    (
        "Temporal failure (%)",
        "critical_temporal_failure_pct",
        "pp",
    ),
    (
        "Relative deadline miss (%)",
        "critical_deadline_miss_pct",
        "pp",
    ),
    (
        "Excess latency P99 (us)",
        "critical_excess_p99_us",
        "us",
    ),
]

rows = []

rng = np.random.default_rng(SEED)

for label, col, unit in metrics:

    p = (
        df.pivot(
            index="rep",
            columns="mode",
            values=col,
        )
        .dropna(subset=["passthrough", "tas"])
        .sort_index()
    )

    pass_v = p["passthrough"].to_numpy(float)
    tas_v  = p["tas"].to_numpy(float)

    delta = tas_v - pass_v

    pass_mean = np.mean(pass_v)
    pass_std  = np.std(pass_v, ddof=1)

    tas_mean = np.mean(tas_v)
    tas_std  = np.std(tas_v, ddof=1)

    delta_mean = np.mean(delta)

    # Bootstrap paired CI for mean delta
    boot = np.empty(BOOT)

    for i in range(BOOT):
        sample = rng.choice(
            delta,
            size=len(delta),
            replace=True,
        )
        boot[i] = np.mean(sample)

    ci_low, ci_high = np.percentile(
        boot,
        [2.5, 97.5],
    )

    # Paired two-sided Wilcoxon
    try:
        w = wilcoxon(
            tas_v,
            pass_v,
            alternative="two-sided",
            zero_method="wilcox",
            method="auto",
        )
        pvalue = w.pvalue
    except ValueError:
        pvalue = np.nan

    wins = int(np.sum(delta < 0))
    ties = int(np.sum(np.isclose(delta, 0)))
    worse = int(np.sum(delta > 0))

    relative_change = np.nan

    if pass_mean != 0:
        relative_change = (
            (tas_mean - pass_mean)
            / pass_mean
            * 100
        )

    rows.append(
        {
            "Metric": label,

            "Passthrough_mean":
                round(pass_mean, 4),

            "Passthrough_std":
                round(pass_std, 4),

            "TAS_mean":
                round(tas_mean, 4),

            "TAS_std":
                round(tas_std, 4),

            "Delta_TAS_minus_PASS":
                round(delta_mean, 4),

            "Delta_unit":
                unit,

            "Relative_change_pct":
                (
                    round(relative_change, 2)
                    if np.isfinite(relative_change)
                    else ""
                ),

            "Bootstrap_CI95_low":
                round(ci_low, 4),

            "Bootstrap_CI95_high":
                round(ci_high, 4),

            "Wilcoxon_p":
                (
                    round(pvalue, 6)
                    if np.isfinite(pvalue)
                    else ""
                ),

            "TAS_better":
                wins,

            "Tie":
                ties,

            "TAS_worse":
                worse,

            "Pairs":
                len(delta),
        }
    )

out = pd.DataFrame(rows)
out.to_csv(OUTPUT, index=False)

print(out.to_string(index=False))
print()
print("Saved:", OUTPUT)
