#!/usr/bin/env python3
"""
Lightweight preview for TAS-UPF deadline campaign v1.

Read-only: it does not modify experimental results.

Usage:
    python3 preview_deadline_results.py

Optional:
    python3 preview_deadline_results.py --root /path/to/results
"""

from __future__ import annotations

import argparse
import csv
import math
import statistics as st
from collections import defaultdict
from pathlib import Path

EXPECTED = {
    "e2e_reference": 20,
    "deadline_hyperperiod": 40,
    "deadline_load": 80,
    "deadline_traffic": 30,
    "deadline_scalability": 60,
}

TREATMENT = {
    "e2e_reference": "mode",
    "deadline_hyperperiod": "hyperperiod_us",
    "deadline_load": "capacity_fraction",
    "deadline_traffic": "traffic_model",
    "deadline_scalability": "k",
}


def num(x):
    if x is None:
        return None
    s = str(x).strip()
    if not s or s.lower() in {"nan", "none", "n/a"}:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def integer(x):
    v = num(x)
    return int(v) if v is not None else 0


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def latest(root, name):
    dirs = [
        p for p in root.glob(f"{name}_*")
        if p.is_dir() and (p / "runs.csv").exists()
    ]
    if not dirs:
        return None
    return max(dirs, key=lambda p: p.stat().st_mtime)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return st.mean(xs) if xs else None


def maximum(xs):
    xs = [x for x in xs if x is not None]
    return max(xs) if xs else None


def minimum(xs):
    xs = [x for x in xs if x is not None]
    return min(xs) if xs else None


def fmt(x, d=3):
    return "n/a" if x is None else f"{x:.{d}f}"


def sortkey(x):
    try:
        return (0, float(x))
    except Exception:
        order = {"passthrough": 0, "tas": 1, "cbr": 0, "poisson": 1, "onoff": 2}
        return (1, order.get(str(x), 999), str(x))


def aggregate_group(rows):
    samples = sum(integer(r.get("deadline_samples_total")) for r in rows)
    misses = sum(integer(r.get("deadline_misses_total")) for r in rows)
    zero_runs = sum(integer(r.get("deadline_misses_total")) == 0 for r in rows)
    dmr = misses / samples if samples else None

    return {
        "n": len(rows),
        "samples": samples,
        "misses": misses,
        "zero_runs": zero_runs,
        "dmr": dmr,
        "worst_margin": minimum(num(r.get("deadline_worst_margin_us")) for r in rows),
        "mean_margin": mean(num(r.get("deadline_worst_margin_us")) for r in rows),
        "e2e_max": maximum(num(r.get("e2e_latency_max_us")) for r in rows),
        "e2e_max_mean": mean(num(r.get("e2e_latency_max_us")) for r in rows),
        "jitter_mean": mean(num(r.get("e2e_jitter_mean_us")) for r in rows),
        "loss_mean": mean(num(r.get("trex_packet_loss_ratio")) for r in rows),
        "queue_full": sum(integer(r.get("tas_queue_full_drops")) for r in rows),
        "late_releases": sum(integer(r.get("tas_late_releases")) for r in rows),
    }


def line(label, s):
    return (
        f"{label:18s} "
        f"runs={s['n']:2d} "
        f"zero={s['zero_runs']:2d}/{s['n']:<2d} "
        f"samples={s['samples']:>10d} "
        f"miss={s['misses']:>8d} "
        f"DMR={fmt(s['dmr'], 9):>11s} "
        f"worst_margin={fmt(s['worst_margin']):>10s} us "
        f"E2Emax={fmt(s['e2e_max']):>10s} us "
        f"jitter={fmt(s['jitter_mean']):>9s} us"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--root",
        type=Path,
        default=Path.home() / "Agentic-B5G-QoS-TSN" / "results" /
                "tas_upf_deadline_campaign_v1",
    )
    args = ap.parse_args()
    root = args.root.expanduser().resolve()

    print("=" * 100)
    print("TAS-UPF DEADLINE CAMPAIGN — LIGHT PREVIEW")
    print("=" * 100)
    print("Root:", root)
    print()

    all_rows = {}
    total_runs = 0

    print("COMPLETENESS")
    for name, expected in EXPECTED.items():
        d = latest(root, name)
        if d is None:
            print(f"  {name:22s}: MISSING")
            all_rows[name] = []
            continue
        rows = read_csv(d / "runs.csv")
        all_rows[name] = rows
        total_runs += len(rows)
        print(f"  {name:22s}: {len(rows):3d}/{expected:<3d}  {d.name}")

    print(f"\nTOTAL: {total_runs}/230")

    every = [r for rows in all_rows.values() for r in rows]
    if not every:
        raise SystemExit("No runs.csv found.")

    overall = aggregate_group(every)

    print("\n" + "=" * 100)
    print("GLOBAL DEADLINE PREVIEW")
    print("=" * 100)
    print(f"Deadline samples : {overall['samples']}")
    print(f"Deadline misses  : {overall['misses']}")
    print(f"Observed DMR     : {fmt(overall['dmr'], 12)}")
    print(f"Zero-miss runs   : {overall['zero_runs']}/{overall['n']}")
    print(f"Worst margin     : {fmt(overall['worst_margin'])} us")
    print(f"Late releases    : {overall['late_releases']}")
    print(f"Queue-full drops : {overall['queue_full']}")
    print(f"Max E2E observed : {fmt(overall['e2e_max'])} us")
    print(f"Mean run jitter  : {fmt(overall['jitter_mean'])} us")

    for name in EXPECTED:
        rows = all_rows[name]
        if not rows:
            continue

        field = TREATMENT[name]
        grouped = defaultdict(list)
        for r in rows:
            grouped[str(r.get(field, ""))].append(r)

        print("\n" + "=" * 100)
        print(name.upper(), f"— grouped by {field}")
        print("=" * 100)

        summaries = {}
        for key in sorted(grouped, key=sortkey):
            s = aggregate_group(grouped[key])
            summaries[key] = s
            print(line(key, s))

        if name == "e2e_reference":
            p = summaries.get("passthrough")
            t = summaries.get("tas")
            if p and t:
                d_e2e = None
                if t["e2e_max_mean"] is not None and p["e2e_max_mean"] is not None:
                    d_e2e = t["e2e_max_mean"] - p["e2e_max_mean"]

                d_jit = None
                if t["jitter_mean"] is not None and p["jitter_mean"] is not None:
                    d_jit = t["jitter_mean"] - p["jitter_mean"]

                print("\nPREVIEW:")
                print(
                    "  TAS - passthrough mean run E2E-max difference: "
                    f"{fmt(d_e2e)} us"
                )
                print(
                    "  TAS - passthrough mean jitter difference: "
                    f"{fmt(d_jit)} us"
                )

        elif name == "deadline_load":
            ordered = sorted(
                ((float(k), v) for k, v in summaries.items()),
                key=lambda x: x[0]
            )
            bad = [rho for rho, s in ordered if s["misses"] > 0]
            good = [
                rho for rho, s in ordered
                if s["misses"] == 0 and s["zero_runs"] == s["n"]
            ]
            print("\nPREVIEW:")
            print(
                "  Highest tested rho with 0 observed deadline misses:",
                fmt(max(good), 2) if good else "none"
            )
            print(
                "  First rho with observed deadline miss:",
                fmt(min(bad), 2) if bad else "none in tested range"
            )

        elif name == "deadline_scalability":
            ordered = sorted(
                ((int(float(k)), v) for k, v in summaries.items()),
                key=lambda x: x[0]
            )
            bad = [k for k, s in ordered if s["misses"] > 0]
            good = [
                k for k, s in ordered
                if s["misses"] == 0 and s["zero_runs"] == s["n"]
            ]
            print("\nPREVIEW:")
            print(
                "  Highest tested K with 0 observed deadline misses:",
                max(good) if good else "none"
            )
            print(
                "  First K with observed deadline miss:",
                min(bad) if bad else "none in tested range"
            )

        elif name in {"deadline_hyperperiod", "deadline_traffic"}:
            good = [
                k for k, s in summaries.items()
                if s["misses"] == 0 and s["zero_runs"] == s["n"]
            ]
            bad = [k for k, s in summaries.items() if s["misses"] > 0]
            print("\nPREVIEW:")
            print(
                "  Conditions with 0 observed deadline misses:",
                ", ".join(good) if good else "none"
            )
            print(
                "  Conditions with observed misses:",
                ", ".join(bad) if bad else "none"
            )

    print("\n" + "=" * 100)
    print("QUICK READ")
    print("=" * 100)

    load_rows = all_rows.get("deadline_load", [])
    scal_rows = all_rows.get("deadline_scalability", [])
    traffic_rows = all_rows.get("deadline_traffic", [])
    hp_rows = all_rows.get("deadline_hyperperiod", [])

    def all_zero(rows):
        return bool(rows) and all(integer(r.get("deadline_misses_total")) == 0 for r in rows)

    if all_zero(hp_rows):
        print("[GOOD] All tested hyperperiod runs had zero observed deadline misses.")
    if all_zero(traffic_rows):
        print("[GOOD] CBR/Poisson/ON-OFF had zero observed deadline misses in every run.")

    if all_zero(load_rows):
        print("[GOOD] No deadline misses appeared anywhere in the tested load range.")
    else:
        print("[INFO] Load sweep contains misses; inspect the operating boundary above.")

    if all_zero(scal_rows):
        print("[GOOD] No deadline misses appeared up to the largest tested K.")
    else:
        print("[INFO] Scalability sweep contains misses; inspect the K boundary above.")

    if overall["misses"] == 0:
        print("[GOOD] Across all 230 runs, no deadline miss was observed.")
    else:
        print(
            "[INFO] Deadline misses exist somewhere in the campaign. "
            "That can still be scientifically strong if they are confined to stressed conditions."
        )

    print(
        "\nImportant: this is a descriptive preview only. "
        "It does not by itself establish a universal hard-real-time guarantee."
    )


if __name__ == "__main__":
    main()
