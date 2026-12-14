#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics as stats
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

CAMPAIGNS = {
    "scheduler": 40,
    "hyperperiod": 40,
    "packet_size": 50,
    "queue_size": 40,
    "load": 80,
    "scalability": 70,
    "gate_allocation": 50,
    "traffic_model": 30,
}

TREATMENT_FIELD = {
    "scheduler": "mode",
    "hyperperiod": "hyperperiod_us",
    "packet_size": "packet_size",
    "queue_size": "queue_size",
    "load": "capacity_fraction",
    "scalability": "k",
    "gate_allocation": "label",
    "traffic_model": "traffic_model",
}

T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
    11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
    21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
    26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}


def fnum(v: Any) -> float | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in {"none", "nan", "n/a"}:
        return None
    try:
        x = float(s)
    except Exception:
        return None
    return x if math.isfinite(x) else None


def inum(v: Any) -> int:
    x = fnum(v)
    return int(x) if x is not None else 0


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def meanv(values: Iterable[float | None]) -> float | None:
    xs = [x for x in values if x is not None]
    return stats.mean(xs) if xs else None


def maxv(values: Iterable[float | None]) -> float | None:
    xs = [x for x in values if x is not None]
    return max(xs) if xs else None


def stat(values: Iterable[float | None]) -> dict[str, Any]:
    xs = [x for x in values if x is not None]
    n = len(xs)
    if not n:
        return {"n": 0, "mean": None, "sd": None, "ci95": None}
    m = stats.mean(xs)
    sd = stats.stdev(xs) if n > 1 else 0.0
    ci = 0.0
    if n > 1:
        ci = T95.get(n - 1, 1.96) * sd / math.sqrt(n)
    return {"n": n, "mean": m, "sd": sd, "ci95": ci}


def fmt(x: float | None, d: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{d}f}"


def fmt_stat(values: Iterable[float | None], d: int = 3) -> str:
    s = stat(values)
    if not s["n"]:
        return "n/a"
    return (
        f"{s['mean']:.{d}f} ± {s['sd']:.{d}f} "
        f"[CI95 ±{s['ci95']:.{d}f}]"
    )


def treatment_sort(v: str):
    try:
        return (0, float(v))
    except Exception:
        order = {
            "passthrough": 0, "drain": 1, "strict": 2, "tas": 3,
            "cbr": 0, "poisson": 1, "onoff": 2,
        }
        return (1, order.get(v, 999), v)


def latest_campaign(root: Path, name: str) -> Path | None:
    direct = root / name
    if (direct / "runs.csv").exists():
        return direct
    xs = [
        p for p in root.glob(f"{name}_*")
        if p.is_dir() and (p / "runs.csv").exists()
    ]
    return max(xs, key=lambda p: p.stat().st_mtime) if xs else None


def autodetect_root() -> Path:
    home = Path.home()
    candidates = [
        home / "Agentic-B5G-QoS-TSN" / "experiments" /
        "reviewer_campaigns" / "paper_v4" / "results",
        home / "Agentic-B5G-QoS-TSN" / "results" /
        "reviewer_campaigns_paper_v4",
    ]
    for root in candidates:
        if root.exists() and latest_campaign(root, "scheduler"):
            return root
    raise SystemExit("Results root not found. Use --root PATH.")


def capacity_reference(root: Path) -> Path | None:
    candidates = [
        root / "capacity_reference.json",
        root.parent / "capacity_reference.json",
        Path.home() / "Agentic-B5G-QoS-TSN" / "experiments" /
        "reviewer_campaigns" / "paper_v4" / "capacity_reference.json",
        Path.home() / "Agentic-B5G-QoS-TSN" / "results" /
        "reviewer_campaigns_paper_v4" / "capacity_reference.json",
    ]
    return next((p for p in candidates if p.exists()), None)


def build_records(d: Path) -> list[dict[str, Any]]:
    runs = read_csv(d / "runs.csv")
    slices = read_csv(d / "slices.csv")

    by_run: dict[str, list[dict[str, str]]] = defaultdict(list)
    for s in slices:
        by_run[s.get("run_id", "")].append(s)

    out = []
    for r in runs:
        run_id = r.get("run_id", "")
        ss = by_run.get(run_id, [])

        lat_tx = sum(inum(s.get("latency_tx_packets")) for s in ss)
        lat_rx = sum(inum(s.get("latency_rx_packets")) for s in ss)
        upf = sum(inum(s.get("upf_packets")) for s in ss)
        enq = sum(inum(s.get("tas_enqueued")) for s in ss)
        rel = sum(inum(s.get("tas_released")) for s in ss)

        rec = dict(r)
        rec.update({
            "_rep": inum(r.get("repetition")),
            "_lat": meanv(fnum(s.get("latency_avg_us")) for s in ss),
            "_jit": meanv(fnum(s.get("latency_jitter_us")) for s in ss),
            "_latmax": maxv(fnum(s.get("latency_max_us")) for s in ss),
            "_hold": meanv(fnum(s.get("tas_hold_mean_us")) for s in ss),
            "_holdmax": maxv(fnum(s.get("tas_hold_max_us")) for s in ss),
            "_peak": maxv(fnum(s.get("tas_peak_occupancy")) for s in ss),
            "_probe": (lat_rx / lat_tx) if lat_tx else None,
            "_upf": upf,
            "_enq": enq,
            "_rel": rel,
            "_upf_drop": sum(inum(s.get("upf_drops")) for s in ss),
            "_full": sum(inum(s.get("tas_dropped_full")) for s in ss),
            "_late": sum(inum(s.get("tas_dropped_late")) for s in ss),
            "_target_mbps": sum(fnum(s.get("target_mbps")) or 0 for s in ss),
            "_proc": fnum(r.get("process_cycles_per_packet")),
            "_task": fnum(r.get("task_cycles_per_released_packet")),
            "_cpu": fnum(r.get("bess_cpu_used_mean")),
            "_loss": fnum(r.get("trex_packet_loss_ratio")),
        })
        out.append(rec)
    return out


def groups(records, field):
    g = defaultdict(list)
    for r in records:
        g[str(r.get(field, ""))].append(r)
    return g


def paired(a, b, metric):
    aa = {r["_rep"]: r for r in a}
    bb = {r["_rep"]: r for r in b}
    out = []
    for rep in sorted(set(aa) & set(bb)):
        x, y = aa[rep].get(metric), bb[rep].get(metric)
        if x is not None and y is not None:
            out.append(float(x) - float(y))
    return out


def linreg(xs, ys):
    xm, ym = stats.mean(xs), stats.mean(ys)
    sxx = sum((x - xm) ** 2 for x in xs)
    slope = sum((x - xm) * (y - ym) for x, y in zip(xs, ys)) / sxx
    intercept = ym - slope * xm
    sst = sum((y - ym) ** 2 for y in ys)
    ssr = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    return slope, intercept, 1 - ssr / sst if sst else 1.0


class Report:
    def __init__(self):
        self.lines = []

    def add(self, s=""):
        self.lines.append(s)

    def section(self, s):
        self.add()
        self.add("=" * 78)
        self.add(s)
        self.add("=" * 78)

    def text(self):
        return "\n".join(self.lines) + "\n"


def report_global(R, root, dirs, recs):
    R.section("1. GLOBAL SANITY CHECK")
    total = 0
    warnings = []

    for name, expected in CAMPAIGNS.items():
        rr = recs.get(name, [])
        total += len(rr)
        state = {}
        d = dirs.get(name)
        if d and (d / "state.json").exists():
            try:
                state = read_json(d / "state.json")
            except Exception:
                pass

        failed = int(state.get("failed", 0) or 0)
        status = state.get("status", "unknown")
        R.add(
            f"{name:18s} runs={len(rr):3d}/{expected:<3d} "
            f"failed={failed:<2d} status={status}"
        )

        gg = groups(rr, TREATMENT_FIELD[name])
        counts = {k: len(v) for k, v in sorted(gg.items(), key=lambda kv: treatment_sort(kv[0]))}
        R.add(" " * 20 + f"treatments={counts}")

        if len(rr) != expected:
            warnings.append(f"{name}: expected {expected}, found {len(rr)}")
        if failed:
            warnings.append(f"{name}: failed={failed}")
        for k, n in counts.items():
            if n != 10:
                warnings.append(f"{name}/{k}: expected 10 reps, found {n}")

    allr = [r for rr in recs.values() for r in rr]
    R.add()
    R.add(f"Scientific runs found: {total}/400")
    R.add(f"Results root: {root}")
    R.add(f"Probe delivery: {fmt_stat((r['_probe'] for r in allr), 6)}")
    R.add(f"UPF drops total: {sum(r['_upf_drop'] for r in allr)}")
    R.add(f"TAS full drops total: {sum(r['_full'] for r in allr)}")
    R.add(f"TAS late drops total: {sum(r['_late'] for r in allr)}")

    upf_enq = []
    enq_rel = []
    bad = 0
    for r in allr:
        if r["_upf"] > 0 and r["_enq"] > 0:
            m = abs(r["_upf"] - r["_enq"]) / r["_upf"]
            upf_enq.append(m)
            if m > 0.001:
                bad += 1
        if r["_enq"] > 0 and r["_rel"] > 0:
            enq_rel.append(abs(r["_enq"] - r["_rel"]) / r["_enq"])

    R.add(f"UPF->enqueue mismatch: {fmt_stat(upf_enq, 8)}")
    R.add(f"enqueue->release mismatch: {fmt_stat(enq_rel, 8)}")
    R.add(f"Runs with UPF->enqueue mismatch >0.1%: {bad}")

    if warnings:
        R.add("WARNINGS:")
        for w in warnings:
            R.add(f"  - {w}")
    else:
        R.add("SANITY RESULT: PASS")


def report_capacity(R, root):
    R.section("2. CAPACITY REFERENCE")
    p = capacity_reference(root)
    if not p:
        R.add("capacity_reference.json not found")
        return
    ref = read_json(p)
    R.add(f"File: {p}")
    R.add(f"R_eff: {ref.get('r_eff_mbps')} Mbps")
    R.add(f"Loss threshold: {ref.get('loss_threshold')}")
    R.add(f"Upper/lossy bound: {ref.get('upper_lossy_mbps')} Mbps")
    R.add(f"K={ref.get('k')} packet={ref.get('packet_size')} B mode={ref.get('mode')}")
    R.add(f"MBR per slice: {ref.get('mbr_kbps_per_slice')} kbps")
    for x in ref.get("observations", []):
        R.add(
            f"  {float(x.get('rate_mbps',0)):8.1f} Mbps "
            f"good={x.get('good')} loss={x.get('loss_ratio')} "
            f"upf_drops={x.get('upf_drops')}"
        )


def report_scheduler(R, rr):
    R.section("3. SCHEDULER")
    gg = groups(rr, "mode")
    for mode in ["passthrough", "drain", "strict", "tas"]:
        g = gg.get(mode, [])
        if not g:
            continue
        R.add(f"{mode.upper()} n={len(g)}")
        R.add(f"  E2E  : {fmt_stat((r['_lat'] for r in g))} us")
        R.add(f"  hold : {fmt_stat((r['_hold'] for r in g))} us")
        R.add(f"  proc : {fmt_stat((r['_proc'] for r in g))} cyc/pkt")
        R.add(f"  task : {fmt_stat((r['_task'] for r in g))} cyc/release")
        R.add(f"  CPU  : {fmt_stat((r['_cpu'] for r in g))}")
        R.add(
            f"  drops: UPF={sum(r['_upf_drop'] for r in g)} "
            f"full={sum(r['_full'] for r in g)} late={sum(r['_late'] for r in g)}"
        )

    base = gg.get("passthrough", [])
    if base:
        R.add("Paired deltas vs PASSTHROUGH:")
        for mode in ["drain", "strict", "tas"]:
            g = gg.get(mode, [])
            if not g:
                continue
            dl = paired(g, base, "_lat")
            dp = paired(g, base, "_proc")
            sl, sp = stat(dl), stat(dp)
            bp = meanv(r["_proc"] for r in base)
            mp = meanv(r["_proc"] for r in g)
            ratio = mp / bp if mp is not None and bp else None
            R.add(
                f"  {mode:12s} ΔE2E={fmt(sl['mean'])} us "
                f"[CI95 ±{fmt(sl['ci95'])}] "
                f"Δproc={fmt(sp['mean'])} ratio={fmt(ratio)}x"
            )

        tas = gg.get("tas", [])
        if tas:
            dl = meanv(paired(tas, base, "_lat"))
            h = meanv(r["_hold"] for r in tas)
            if dl is not None and h is not None:
                R.add(
                    f"TAS cross-layer: paired ΔE2E={dl:.3f} us, "
                    f"internal hold={h:.3f} us, residual={dl-h:.3f} us"
                )


def report_hyperperiod(R, rr):
    R.section("4. HYPERPERIOD")
    gg = groups(rr, "hyperperiod_us")
    R.add(
        "T(us) | E2E(us) | hold(us) | theory 2T/9 | error(%) | "
        "task cyc/rel | drops"
    )
    xs, yh, yl = [], [], []

    for ts, g in sorted(gg.items(), key=lambda kv: float(kv[0])):
        t = float(ts)
        lat = meanv(r["_lat"] for r in g)
        hold = meanv(r["_hold"] for r in g)
        task = meanv(r["_task"] for r in g)
        theory = 2 * t / 9
        err = 100 * (hold - theory) / theory if hold is not None else None
        drops = sum(r["_upf_drop"] + r["_full"] + r["_late"] for r in g)
        R.add(
            f"{t:5.0f} | {fmt(lat):>8s} | {fmt(hold):>8s} | "
            f"{theory:11.3f} | {fmt(err):>8s} | {fmt(task):>12s} | {drops}"
        )
        if lat is not None and hold is not None:
            xs.append(t); yh.append(hold); yl.append(lat)

    if len(xs) >= 2:
        a,b,r2 = linreg(xs,yh)
        c,d,r2e = linreg(xs,yl)
        e,f,r2h = linreg(yh,yl)
        R.add(f"hold = {a:.6f}*T + {b:.3f}; R^2={r2:.8f}")
        R.add(f"E2E  = {c:.6f}*T + {d:.3f}; R^2={r2e:.8f}")
        R.add(f"E2E  = {e:.6f}*hold + {f:.3f}; R^2={r2h:.8f}")


def report_generic(R, title, rr, field):
    R.section(title)
    gg = groups(rr, field)
    R.add(
        f"{field:18s} | n | E2E | jitter | hold | peakQ | "
        "proc cyc/pkt | task cyc/rel | probe | drops"
    )
    for k,g in sorted(gg.items(), key=lambda kv: treatment_sort(kv[0])):
        drops = sum(r["_upf_drop"] + r["_full"] + r["_late"] for r in g)
        R.add(
            f"{k:18s} | {len(g):2d} | {fmt(meanv(r['_lat'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_jit'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_hold'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_peak'] for r in g)):>6s} | "
            f"{fmt(meanv(r['_proc'] for r in g)):>12s} | "
            f"{fmt(meanv(r['_task'] for r in g)):>12s} | "
            f"{fmt(meanv(r['_probe'] for r in g),6):>8s} | {drops}"
        )


def report_load(R, rr):
    R.section("7. LOAD / SATURATION")
    gg = groups(rr, "capacity_fraction")
    R.add(
        "rho | target Mbps | E2E | hold | peakQ | TRex loss | "
        "UPF drops | full | late | probe"
    )
    hits = []
    for ks,g in sorted(gg.items(), key=lambda kv: float(kv[0])):
        rho = float(ks)
        mbps = meanv(r["_target_mbps"] for r in g)
        loss = meanv(r["_loss"] for r in g)
        upf = sum(r["_upf_drop"] for r in g)
        full = sum(r["_full"] for r in g)
        late = sum(r["_late"] for r in g)
        R.add(
            f"{rho:4.2f} | {fmt(mbps):>11s} | "
            f"{fmt(meanv(r['_lat'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_hold'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_peak'] for r in g)):>6s} | "
            f"{fmt(loss,8):>9s} | {upf:9d} | {full:4d} | {late:4d} | "
            f"{fmt(meanv(r['_probe'] for r in g),6)}"
        )
        if (loss is not None and loss > 0.001) or upf or full or late:
            hits.append(rho)
    R.add(
        f"First rho triggering loss/drop criterion: "
        f"{min(hits):.2f}" if hits else
        "No tested rho triggered the loss/drop criterion."
    )


def report_gate_qfi(R, d):
    R.section("9B. GATE ALLOCATION — PER QFI")
    runs = read_csv(d / "runs.csv")
    slices = read_csv(d / "slices.csv")
    meta = {r["run_id"]: r for r in runs}
    gg = defaultdict(list)
    for s in slices:
        m = meta.get(s.get("run_id",""), {})
        gg[(m.get("label","?"), s.get("qfi","?"))].append(s)

    R.add("treatment            QFI | E2E | hold | peakQ | UPFdrop | full | late")
    for (label,qfi), ss in sorted(
        gg.items(),
        key=lambda kv: (treatment_sort(kv[0][0]), float(kv[0][1]))
    ):
        R.add(
            f"{label:20s} {qfi:>3s} | "
            f"{fmt(meanv(fnum(s.get('latency_avg_us')) for s in ss)):>8s} | "
            f"{fmt(meanv(fnum(s.get('tas_hold_mean_us')) for s in ss)):>8s} | "
            f"{fmt(meanv(fnum(s.get('tas_peak_occupancy')) for s in ss)):>6s} | "
            f"{sum(inum(s.get('upf_drops')) for s in ss):7d} | "
            f"{sum(inum(s.get('tas_dropped_full')) for s in ss):4d} | "
            f"{sum(inum(s.get('tas_dropped_late')) for s in ss):4d}"
        )


def report_traffic(R, rr):
    R.section("10. TRAFFIC MODEL")
    gg = groups(rr, "traffic_model")
    R.add(
        "model | n | E2E | jitter | hold | holdmax | peakQ | "
        "proc cyc/pkt | task cyc/rel | loss | drops"
    )
    for model in ["cbr","poisson","onoff"]:
        g = gg.get(model, [])
        if not g:
            continue
        drops = sum(r["_upf_drop"] + r["_full"] + r["_late"] for r in g)
        R.add(
            f"{model:7s} | {len(g):2d} | "
            f"{fmt(meanv(r['_lat'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_jit'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_hold'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_holdmax'] for r in g)):>8s} | "
            f"{fmt(meanv(r['_peak'] for r in g)):>6s} | "
            f"{fmt(meanv(r['_proc'] for r in g)):>12s} | "
            f"{fmt(meanv(r['_task'] for r in g)):>12s} | "
            f"{fmt(meanv(r['_loss'] for r in g),8):>9s} | {drops}"
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=Path("analysis_report.txt"))
    args = ap.parse_args()

    root = args.root.expanduser().resolve() if args.root else autodetect_root()

    dirs = {}
    recs = {}
    for name in CAMPAIGNS:
        d = latest_campaign(root, name)
        if d:
            dirs[name] = d
            recs[name] = build_records(d)
        else:
            recs[name] = []

    R = Report()
    R.add("TAS-UPF PAPER CAMPAIGN — ANALYSIS REPORT V1")
    R.add("Slices are aggregated inside each run before statistics.")
    R.add(f"Root: {root}")

    report_global(R, root, dirs, recs)
    report_capacity(R, root)
    report_scheduler(R, recs["scheduler"])
    report_hyperperiod(R, recs["hyperperiod"])
    report_generic(R, "5. PACKET SIZE", recs["packet_size"], "packet_size")
    report_generic(R, "6. QUEUE SIZE", recs["queue_size"], "queue_size")
    report_load(R, recs["load"])
    report_generic(R, "8. SCALABILITY", recs["scalability"], "k")
    report_generic(R, "9A. GATE ALLOCATION — RUN LEVEL", recs["gate_allocation"], "label")
    if "gate_allocation" in dirs:
        report_gate_qfi(R, dirs["gate_allocation"])
    report_traffic(R, recs["traffic_model"])

    R.section("11. NOTES")
    R.add("- Statistics are over runs, not slices.")
    R.add("- Slice metrics are first aggregated within each run.")
    R.add("- 95% CIs use Student-t critical values.")
    R.add("- Hyperperiod theory 2T/9 assumes K=3 and approximately equal gates.")
    R.add("- Poisson is the V4 superposition-based approximation, not packet-by-packet exponential gaps.")

    text = R.text()
    print(text, end="")
    args.out.write_text(text, encoding="utf-8")
    print(f"\nSaved: {args.out.resolve()}")


if __name__ == "__main__":
    main()

