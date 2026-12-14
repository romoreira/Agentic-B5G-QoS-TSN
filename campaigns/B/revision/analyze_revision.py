#!/usr/bin/env python3
"""Tables and figures for the COMCOM-D-26-04130 revision campaign.

  python3 analyze_revision.py results/revision/<campaign> [--out DIR]

Reads the block CSVs and, when present, per-run files (packets.csv,
snapshot.json, meta.json, config.json, summary.json). Writes to
<campaign>/analysis (or --out):
  summary.md          compact tables to paste back (one section per block)
  tables/*.csv|.tex   full tables
  figures/*.pdf|.png  figures (skipped if matplotlib is missing)

Only valid runs are used (valid == True, last attempt per run id).
Confidence intervals: 95 % Student t over repetitions. Paired tests:
exact Wilcoxon signed-rank, TAS vs each baseline, paired by (point, rep,
session) — the campaign used the same seed for every mode within a rep.
"""

import argparse
import csv
import itertools
import json
import math
import statistics as st
import sys
from collections import Counter, defaultdict
from pathlib import Path

MODES = ["passthrough", "drain", "strict", "tas", "stock"]
T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306,
       9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
       19: 2.093, 20: 2.086, 24: 2.064, 29: 2.045, 30: 2.042}


# ----------------------------------------------------------------- statistics

def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def tq(df):
    if df <= 0:
        return float("nan")
    if df in T95:
        return T95[df]
    k = max(k for k in T95 if k <= df) if df < 30 else None
    return T95[k] if k else 1.96 + 2.4 / df


def mci(vals):
    """mean, half-width of 95 % CI, n"""
    v = [x for x in vals if x is not None and not math.isnan(x)]
    if not v:
        return None, None, 0
    if len(v) == 1:
        return v[0], 0.0, 1
    return st.fmean(v), tq(len(v) - 1) * st.stdev(v) / math.sqrt(len(v)), len(v)


def wilcoxon_exact(diffs):
    """Two-sided exact Wilcoxon signed-rank p-value (zeros dropped)."""
    d = [x for x in diffs if x is not None and abs(x) > 1e-12]
    n = len(d)
    if n == 0:
        return 1.0
    if n > 20:  # normal approximation
        ranks = _ranks([abs(x) for x in d])
        w = sum(r for r, x in zip(ranks, d) if x > 0)
        mu, sd = n * (n + 1) / 4, math.sqrt(n * (n + 1) * (2 * n + 1) / 24)
        z = (w - mu) / sd
        return math.erfc(abs(z) / math.sqrt(2))
    ranks = _ranks([abs(x) for x in d])
    w_obs = sum(r for r, x in zip(ranks, d) if x > 0)
    total = sum(ranks)
    count = 0
    for signs in itertools.product((0, 1), repeat=n):
        w = sum(r for r, s in zip(ranks, signs) if s)
        if abs(w - total / 2) >= abs(w_obs - total / 2) - 1e-9:
            count += 1
    return count / 2 ** n


def _ranks(a):
    order = sorted(range(len(a)), key=lambda i: a[i])
    r = [0.0] * len(a)
    i = 0
    while i < len(a):
        j = i
        while j + 1 < len(a) and a[order[j + 1]] == a[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def pct(vals, q):
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    return v[min(len(v) - 1, int(q * len(v)))]


def fmt(m, h=None, d=3):
    if m is None:
        return "-"
    if h is None:
        return f"{m:.{d}f}"
    return f"{m:.{d}f}±{h:.{d}f}"


# ------------------------------------------------------------------ loading

CAMPAIGNS = []  # all campaign dirs, oldest first; a block comes from the last one that has it


def block_dir(block, default):
    for c in reversed(CAMPAIGNS):
        if (c / f"{block}.csv").exists():
            return c
    return default


def load_block(cdir, block):
    cdir = block_dir(block, cdir)
    p = cdir / f"{block}.csv"
    if not p.exists():
        return []
    last = {}
    for r in csv.DictReader(open(p)):
        if str(r.get("valid")) not in ("True", "true", "1"):
            continue
        last[(r["id"], r.get("session", ""))] = r
    # The runner fixes each block CSV header at its first run, so columns that
    # only later points have (e.g. deadline in B6) can be missing: complete
    # every row from the run's own per_session.csv when it exists.
    cache = {}
    for (rid, sess), r in last.items():
        if rid not in cache:
            ps = run_dir(cdir, rid) / "per_session.csv"
            cache[rid] = {x["session"]: x for x in csv.DictReader(open(ps))} if ps.exists() else {}
        extra = cache[rid].get(sess)
        if extra:
            for k, v in extra.items():
                if r.get(k) in (None, ""):
                    r[k] = v
    return list(last.values())


def run_dir(cdir, rid):
    for c in reversed(CAMPAIGNS or [cdir]):
        if (c / "runs" / rid).exists():
            return c / "runs" / rid
    return cdir / "runs" / rid


def load_json(p):
    try:
        return json.loads(Path(p).read_text())
    except Exception:  # noqa: BLE001
        return None


def packets(cdir, rid):
    p = run_dir(cdir, rid) / "packets.csv"
    if not p.exists():
        return None
    out = []
    for r in csv.DictReader(open(p)):
        out.append({k: (int(v) if v not in ("",) and v.lstrip("-").isdigit() else v) for k, v in r.items()})
    return out


def windows_of(cdir, rid):
    snap = load_json(run_dir(cdir, rid) / "snapshot.json") or {}
    sched = snap.get("get_schedule") or load_json(run_dir(cdir, rid) / "schedule_requested.json") or {}
    w = {}
    for c in sched.get("classes", []):
        if not c.get("best_effort"):
            w[int(c["qfi"])] = (int(c["window_start_ns"]), int(c["window_end_ns"]))
    return w, int(sched.get("hyperperiod_ns", 1_000_000)), int(sched.get("phase_offset_ns", 0) or 0)


# ----------------------------------------------------------------- writers

class Out:
    def __init__(self, base):
        self.base = base
        (base / "tables").mkdir(parents=True, exist_ok=True)
        (base / "figures").mkdir(parents=True, exist_ok=True)
        self.md = ["# Revision campaign — summary tables", ""]

    def table(self, name, header, rows, title, note=None):
        with open(self.base / "tables" / f"{name}.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        with open(self.base / "tables" / f"{name}.tex", "w") as fh:
            fh.write("\\begin{tabular}{" + "l" * len(header) + "}\n\\toprule\n")
            fh.write(" & ".join(_tex(h) for h in header) + " \\\\\n\\midrule\n")
            for r in rows:
                fh.write(" & ".join(_tex(str(x)) for x in r) + " \\\\\n")
            fh.write("\\bottomrule\n\\end{tabular}\n")
        self.md += [f"## {title}", ""]
        if note:
            self.md += [note, ""]
        self.md.append("| " + " | ".join(header) + " |")
        self.md.append("|" + "---|" * len(header))
        for r in rows:
            self.md.append("| " + " | ".join(str(x) for x in r) + " |")
        self.md.append("")

    def text(self, s):
        self.md += [s, ""]

    def save(self):
        (self.base / "summary.md").write_text("\n".join(self.md) + "\n")


def _tex(s):
    return (s.replace("\\", "\\textbackslash{}").replace("_", "\\_").replace("%", "\\%")
             .replace("±", "$\\pm$").replace("&", "\\&").replace("#", "\\#"))


def plt_or_none():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        plt.rcParams.update({"font.size": 9, "figure.dpi": 150, "savefig.bbox": "tight"})
        return plt
    except Exception:  # noqa: BLE001
        return None


def savefig(plt, fig, out, name):
    for ext in ("pdf", "png"):
        fig.savefig(out.base / "figures" / f"{name}.{ext}")
    plt.close(fig)


MODE_COLORS = {"passthrough": "#8c8c8c", "drain": "#d98c3a", "strict": "#4a7fb5",
               "tas": "#2a9d5c", "stock": "#7a4fa0"}


# ------------------------------------------------------------- paired tests

def paired_vs_tas(rows, metric, keyfields=("point", "rep", "session")):
    """{baseline: (mean diff tas-baseline, p)}"""
    by = defaultdict(dict)
    for r in rows:
        k = tuple(r.get(x, "") for x in keyfields)
        v = f(r.get(metric))
        if v is not None:
            by[k][r["mode"]] = v
    res = {}
    for base in ("passthrough", "drain", "strict", "stock"):
        d = [m["tas"] - m[base] for m in by.values() if "tas" in m and base in m]
        if d:
            res[base] = (st.fmean(d), wilcoxon_exact(d), len(d))
    return res


# ------------------------------------------------------------------- blocks

def block_b1(cdir, out, plt):
    rows = load_block(cdir, "B1_conformance")
    if not rows:
        return
    g = defaultdict(list)
    for r in rows:
        g[(r["mode"], r["session"])].append(r)
    hdr = ["mode", "QFI", "reps", "C_sent (95% CI)", "C_min", "C_received", "lost", "hold_mean_us",
           "hold_p99_us", "tx_to_rx_p99_us", "release_to_rx_p50_us"]
    T = []
    for (m, q), R in sorted(g.items(), key=lambda x: (MODES.index(x[0][0]), x[0][1])):
        c, h, n = mci([f(r["C_sent"]) for r in R])
        T.append([m, q, n, fmt(c, h), fmt(min(f(r["C_sent"]) for r in R)),
                  fmt(mci([f(r["C_received"]) for r in R])[0]),
                  sum(int(f(r["lost_end_to_end"]) or 0) for r in R),
                  fmt(mci([(f(r["hold_mean_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                  fmt(mci([(f(r["hold_p99_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                  fmt(mci([(f(r["tx_to_rx_p99_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                  fmt(mci([(f(r["release_to_rx_p50_ns"]) or 0) / 1e3 for r in R])[0], d=1)])
    out.table("B1_conformance", hdr, T, "B1 — Conformance at the E1 point",
              "C over **sent** packets, fixed theta = 0, application windows QFI1 [0,333), QFI2 [333,666), "
              "QFI3 [666,1000) us. 10 paired repetitions.")
    pt = paired_vs_tas(rows, "C_sent", ("rep", "session"))
    out.table("B1_paired", ["baseline", "mean ΔC (TAS−baseline)", "Wilcoxon p", "pairs"],
              [[b, fmt(d), f"{p:.2g}", n] for b, (d, p, n) in pt.items()],
              "B1 — Paired test of C_sent, TAS vs baselines")

    # packet level: C*/H*, delta_sw, late-phase, fate
    per = defaultdict(lambda: defaultdict(list))
    fate = defaultdict(Counter)
    hold_cdf = defaultdict(list)
    for rid in sorted({r["id"] for r in rows}):
        P = packets(cdir, rid)
        if P is None:
            continue
        mode = next(r["mode"] for r in rows if r["id"] == rid)
        W, H, off = windows_of(cdir, rid)
        for p in P:
            q = p["class_value"] if isinstance(p.get("class_value"), int) else p.get("session")
            if not isinstance(q, int) or q not in W:
                continue
            a, b = W[q]
            if p["event"]:
                fate[mode][p["event"]] += 1
            if not all(isinstance(p.get(k), int) for k in ("q_ns", "r_ns", "rx_ns")):
                continue
            d_i = p["rx_ns"] - p["r_ns"]
            ph = (p["q_ns"] + d_i + off) % H
            h_star = 0 if a <= ph < b else (a - ph) % H
            hold = p["r_ns"] - p["q_ns"]
            qph = (p["q_ns"] + off) % H
            gate_wait = 0 if a <= qph < b else (a - qph) % H
            per[(mode, q)]["hstar"].append(h_star)
            per[(mode, q)]["hold"].append(hold)
            per[(mode, q)]["dsw"].append(hold - gate_wait)
            per[(mode, q)]["n"].append(1)
            hold_cdf[mode].append(hold / 1e3)
            if p.get("rx_in_window") == 0:
                rel_ok = p.get("r_in_window") == 1
                late = ((p["rx_phase_ns"] - b) % H) / 1e3
                per[(mode, q)]["late_after_close_us"].append(late)
                per[(mode, q)]["late_released_in_window"].append(1 if rel_ok else 0)
    if per:
        T = []
        for (m, q), d in sorted(per.items(), key=lambda x: (MODES.index(x[0][0]), x[0][1])):
            hs, ho = d["hstar"], d["hold"]
            T.append([m, q, len(ho), fmt(st.fmean(hs) / 1e3, d=1), fmt(st.fmean(ho) / 1e3, d=1),
                      fmt((st.fmean(ho) - st.fmean(hs)) / 1e3, d=1),
                      fmt(pct(d["dsw"], .5) / 1e3, d=1) if m == "tas" else "-",
                      fmt(pct(d["dsw"], .99) / 1e3, d=1) if m == "tas" else "-",
                      len(d["late_after_close_us"]),
                      fmt(pct(d["late_after_close_us"], .5), d=1) if d["late_after_close_us"] else "-",
                      fmt(pct(d["late_after_close_us"], .9), d=1) if d["late_after_close_us"] else "-",
                      sum(d["late_released_in_window"]) if d["late_after_close_us"] else "-"])
        out.table("B1_packet_level",
                  ["mode", "QFI", "packets", "H*_mean_us", "H_mean_us", "ΔH_us", "δ_sw p50_us", "δ_sw p99_us",
                   "out_of_window", "late p50 after close_us", "late p90 after close_us", "late but released in window"],
                  T, "B1 — Packet level: H* (model optimum with measured d_i), ΔH, δ_sw, late-phase",
                  "H*: smallest hold placing q_i + h + d_i inside the window (d_i = rx − release, measured); "
                  "C* = 1 for every packet (no serialization constraint), so ΔC = 1 − C_sent. "
                  "δ_sw = hold − gate wait implied by q_i. Late phase: how long after the window closed an "
                  "out-of-window packet arrived; 'released in window' = release was conformant and the miss came "
                  "from downstream delay.")
        out.table("B1_fate", ["mode"] + sorted({e for c in fate.values() for e in c}),
                  [[m] + [fate[m].get(e, 0) for e in sorted({e for c in fate.values() for e in c})]
                   for m in sorted(fate, key=MODES.index)],
                  "B1 — Fate of every probe in TasQueue")
    if plt:
        fig, ax = plt.subplots(figsize=(4.2, 2.6))
        modes = [m for m in MODES if any(r["mode"] == m for r in rows)]
        for i, q in enumerate(sorted({r["session"] for r in rows})):
            xs = [j + (i - 1) * 0.25 for j in range(len(modes))]
            ys, es = [], []
            for m in modes:
                c, h, _ = mci([f(r["C_sent"]) for r in rows if r["mode"] == m and r["session"] == q])
                ys.append(c or 0)
                es.append(h or 0)
            ax.bar(xs, ys, 0.25, yerr=es, capsize=2, label=f"QFI{q}")
        ax.set_xticks(range(len(modes)), modes)
        ax.set_ylabel("C over sent")
        ax.set_ylim(0, 1.05)
        ax.legend(frameon=False, ncol=3, fontsize=7)
        savefig(plt, fig, out, "B1_conformance")
        if hold_cdf:
            fig, ax = plt.subplots(figsize=(4.2, 2.6))
            for m, v in hold_cdf.items():
                v = sorted(v)
                ax.plot(v, [i / len(v) for i in range(len(v))], label=m, color=MODE_COLORS.get(m))
            ax.set_xlabel("hold in TasQueue (us)")
            ax.set_ylabel("CDF")
            ax.set_xscale("symlog", linthresh=1)
            ax.legend(frameon=False, fontsize=7)
            savefig(plt, fig, out, "B1_hold_cdf")


def block_b2(cdir, out, plt):
    rows = load_block(cdir, "B2_operating_points")
    if not rows:
        return
    g = defaultdict(list)
    for r in rows:
        g[(r["point"], r["mode"])].append(r)
    points = sorted({r["point"] for r in rows}, key=lambda p: (p[0], p))
    hdr = ["point", "mode", "runs", "C_sent (95% CI)", "C_min", "loss_%", "lost_before_TQ", "TQ_full", "TQ_late",
           "hold_mean_us", "tx_to_rx_p99_us", "upf_sink_drops"]
    T = []
    for pt in points:
        for m in MODES:
            R = g.get((pt, m))
            if not R:
                continue
            # C per run = mean over sessions; CI over runs
            byrun = defaultdict(list)
            for r in R:
                byrun[r["id"]].append(r)
            Crun = [st.fmean(f(x["C_sent"]) for x in v if f(x["C_sent"]) is not None) for v in byrun.values()
                    if any(f(x["C_sent"]) is not None for x in v)]
            c, h, n = mci(Crun)
            sent = sum(f(r["sent"]) or 0 for r in R)
            lost = sum(f(r["lost_end_to_end"]) or 0 for r in R)
            first = {k: v[0] for k, v in byrun.items()}
            T.append([pt, m, n, fmt(c, h), fmt(min(Crun) if Crun else None),
                      fmt(100 * lost / sent if sent else None, d=3),
                      int(sum(f(r["lost_before_tasqueue"]) or 0 for r in R)),
                      int(sum(f(r.get("ev_drop_queue_full")) or 0 for r in R)),
                      int(sum(f(r.get("ev_drop_late")) or 0 for r in R)),
                      fmt(mci([(f(r["hold_mean_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                      fmt(mci([(f(r["tx_to_rx_p99_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                      int(sum(f(x["upf_sink_drops"]) or 0 for x in first.values()))])
    out.table("B2_operating_points", hdr, T, "B2 — Every operating point",
              "C per run = mean over classes; CI over the 10 repetitions. Losses are probes; TQ_* are TasQueue "
              "drops of probes; upf_sink_drops counts all packets (probes + background) in UPF drop sinks.")
    pt_tests = []
    for pt in points:
        for b, (d, p, n) in paired_vs_tas([r for r in rows if r["point"] == pt], "C_sent").items():
            pt_tests.append([pt, b, fmt(d), f"{p:.2g}", n])
    out.table("B2_paired", ["point", "baseline", "mean ΔC", "Wilcoxon p", "pairs"], pt_tests,
              "B2 — Paired test of C_sent, TAS vs baselines, per point")
    # inter-arrival per phase stream: RX gap jitter vs nominal period
    ia = defaultdict(list)
    for rid in sorted({r["id"] for r in rows}):
        P = packets(cdir, rid)
        if P is None:
            continue
        r0 = next(r for r in rows if r["id"] == rid)
        streams = defaultdict(list)
        for p in P:
            if isinstance(p.get("rx_ns"), int) and isinstance(p.get("tx_ns"), int):
                streams[p["probe_id"] >> 20].append((p["tx_ns"], p["rx_ns"]))
        jit = []
        for v in streams.values():
            v.sort()
            for (t0, x0), (t1, x1) in zip(v, v[1:]):
                jit.append(abs((x1 - x0) - (t1 - t0)) / 1e3)
        if jit:
            ia[(r0["point"], r0["mode"])].append(st.fmean(jit))
    if ia:
        out.table("B2_interarrival", ["point", "mode", "runs", "mean |Δgap| per stream (us, 95% CI)"],
                  [[pt, m, len(v), fmt(*mci(v)[:2], d=1)] for (pt, m), v in
                   sorted(ia.items(), key=lambda x: (x[0][0], MODES.index(x[0][1])))],
                  "B2 — Inter-arrival distortion per probe stream",
                  "|Δgap| = |RX gap − TX gap| between consecutive packets of the same phase stream; 0 = spacing "
                  "preserved. Gating re-times packets to the window, so TAS is expected to change spacing.")
    if plt:
        fig, ax = plt.subplots(figsize=(7.2, 2.6))
        modes = [m for m in MODES if any(r["mode"] == m for r in rows)]
        w = 0.8 / len(modes)
        for i, m in enumerate(modes):
            ys, es = [], []
            for pt in points:
                byrun = defaultdict(list)
                for r in g.get((pt, m), []):
                    byrun[r["id"]].append(f(r["C_sent"]))
                c, h, _ = mci([st.fmean([x for x in v if x is not None]) for v in byrun.values() if any(v)])
                ys.append(c or 0)
                es.append(h or 0)
            ax.bar([j + (i - (len(modes) - 1) / 2) * w for j in range(len(points))], ys, w, yerr=es,
                   capsize=1, color=MODE_COLORS.get(m), label=m)
        ax.set_xticks(range(len(points)), points, rotation=60, ha="right", fontsize=7)
        ax.set_ylabel("C over sent")
        ax.set_ylim(0, 1.05)
        ax.legend(frameon=False, ncol=4, fontsize=7)
        savefig(plt, fig, out, "B2_operating_points")


def onoff_on_count(meta, cfg, t_ns, t0):
    """Number of background sessions in ON at time t (reconstructs isg)."""
    import random
    bg = (meta.get("spec") or {}).get("background") or {}
    if bg.get("model") != "onoff":
        return None
    rng = random.Random(int(bg.get("seed", 0)))
    on, off = float(bg.get("on_ms", 20)) * 1e6, float(bg.get("off_ms", 20)) * 1e6
    n = 0
    for _sid in bg["sessions"]:
        isg = rng.uniform(0, (on + off) / 1e3) * 1e3  # us -> ns
        x = (t_ns - t0 - isg) % (on + off)
        n += (t_ns - t0 >= isg) and x < on
    return n


def block_b3(cdir, out, plt, name="B3_industrial", title="B3 — Industrial case K=32, ρ=1.05"):
    rows = load_block(cdir, name)
    if not rows:
        return
    rows = [r for r in rows if r["session"] == "1"]
    hdr = ["mode", "reps", "QFI1 loss_% (95% CI)", "deadline miss_%", "temporal failure_%", "excess p99_us",
           "excess max_us", "C_sent QFI1", "lost before TQ", "TQ full", "TQ late", "lost after TQ",
           "background delivered_%", "slice policer red (all pkts)"]
    T, losses_loc = [], []
    for m in MODES:
        R = [r for r in rows if r["mode"] == m]
        if not R:
            continue
        loss = [100 * (f(r["lost_end_to_end"]) or 0) / (f(r["sent"]) or 1) for r in R]
        c, h, n = mci(loss)
        bgd = [100 * (f(r["background_received_est"]) or 0) / (f(r["background_sent"]) or 1) for r in R
               if f(r["background_sent"])]
        after = sum((f(r["lost_end_to_end"]) or 0) - (f(r["lost_before_tasqueue"]) or 0)
                    - (f(r.get("ev_drop_queue_full")) or 0) - (f(r.get("ev_drop_late")) or 0)
                    - (f(r.get("ev_drop_unknown_class")) or 0) for r in R)
        T.append([m, n, fmt(c, h, d=4), fmt(mci([f(r.get("deadline_miss_pct")) for r in R])[0], d=4),
                  fmt(mci([f(r.get("temporal_failure_pct")) for r in R])[0], d=4),
                  fmt(mci([(f(r["excess_p99_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                  fmt(max((f(r["excess_max_ns"]) or 0) / 1e3 for r in R), d=1),
                  fmt(mci([f(r["C_sent"]) for r in R])[0]),
                  int(sum(f(r["lost_before_tasqueue"]) or 0 for r in R)),
                  int(sum(f(r.get("ev_drop_queue_full")) or 0 for r in R)),
                  int(sum(f(r.get("ev_drop_late")) or 0 for r in R)), int(after),
                  fmt(mci(bgd)[0], d=2),
                  int(sum(f(r.get("slice_meter_red")) or 0 for r in R)) if any("slice_meter_red" in r for r in R) else "-"])
        sinks, gates = Counter(), Counter()
        for r in R:
            for k, v in json.loads(r.get("upf_sinks_nonzero") or "{}").items():
                sinks[k] += v
            for mod, g in json.loads(r.get("qos_gates_nonzero") or "{}").items():
                for gate, v in g.items():
                    gates[f"{mod}:{gate}"] += v
        losses_loc.append([m, "; ".join(f"{k}={v}" for k, v in sinks.most_common(6)) or "none",
                           "; ".join(f"{k}={v}" for k, v in sorted(gates.items())) or "-"])
    out.table(name, hdr, T, title,
              "Critical flow QFI1: 1000 pps, 128 B payload, window 125 us, relative deadline 2000 us on TX→RX. "
              "Loss localisation per probe: before TasQueue / TasQueue full / TasQueue late / after TasQueue. "
              "Background delivered = RETURN rx_packets_phy − probes over packets sent.")
    out.table(f"{name}_sinks", ["mode", "UPF drop sinks (all packets, sum over reps)",
                                "QoS meter gates (1 green, 2 yellow, 3 red, 4 fail, 5 unmetered/status, 0 unconnected)"],
              losses_loc, f"{name.split('_')[0]} — Where the UPF dropped packets")
    for b, (d, p, n) in paired_vs_tas(rows, "temporal_failure_pct", ("rep",)).items():
        out.text(f"Paired temporal failure TAS−{b}: mean {d:+.4f} pp, Wilcoxon p={p:.2g} (n={n})")
    # ON/OFF alignment
    on_all, on_bad = defaultdict(list), defaultdict(list)
    for rid in sorted({r["id"] for r in rows}):
        P = packets(cdir, rid)
        meta = load_json(run_dir(cdir, rid) / "meta.json")
        cfg = load_json(run_dir(cdir, rid) / "config.json") or {}
        if P is None or not meta:
            continue
        mode = cfg.get("mode")
        t0 = min(p["tx_ns"] for p in P if isinstance(p.get("tx_ns"), int))
        dl = float(cfg.get("deadline_us", 2000)) * 1e3
        for p in P:
            if not isinstance(p.get("tx_ns"), int):
                continue
            n_on = onoff_on_count(meta, cfg, p["tx_ns"], t0)
            if n_on is None:
                continue
            on_all[mode].append(n_on)
            bad = (not isinstance(p.get("rx_ns"), int)) or (p["rx_ns"] - p["tx_ns"] > dl)
            if bad:
                on_bad[mode].append(n_on)
    if on_all:
        out.table(f"{name}_onoff", ["mode", "probes", "mean ON sessions (all)", "failures",
                                    "mean ON sessions (at failures)"],
                  [[m, len(on_all[m]), fmt(st.fmean(on_all[m]), d=2), len(on_bad[m]),
                    fmt(st.fmean(on_bad[m]), d=2) if on_bad[m] else "-"] for m in sorted(on_all, key=MODES.index)],
                  f"{name.split('_')[0]} — Failures vs background ON/OFF phase",
                  "ON sessions reconstructed from the seeded ON/OFF phases (30 background sessions, 20/20 ms); "
                  "alignment is approximate (TRex start latency ~2 ms).")
    if plt and T:
        fig, ax = plt.subplots(figsize=(4.2, 2.4))
        ms = [t[0] for t in T]
        vals = [mci([f(r.get("temporal_failure_pct")) for r in rows if r["mode"] == m]) for m in ms]
        ax.bar(range(len(ms)), [v[0] or 0 for v in vals], yerr=[v[1] or 0 for v in vals], capsize=2,
               color=[MODE_COLORS.get(m) for m in ms])
        ax.set_xticks(range(len(ms)), ms)
        ax.set_ylabel("QFI1 temporal failure (%)")
        ax.set_yscale("symlog", linthresh=0.01)
        savefig(plt, fig, out, name)


def block_b5(cdir, out, plt):
    rows = load_block(cdir, "B5_sync_pdv")
    if not rows:
        return
    g = defaultdict(list)
    for r in rows:
        g[(r["point"], r["mode"])].append(r)
    sig = lambda p: float(p.replace("sigma", ""))
    phase = defaultdict(list)
    for rid in sorted({r["id"] for r in rows}):
        P = packets(cdir, rid)
        if P is None:
            continue
        r0 = next(r for r in rows if r["id"] == rid)
        W, H, off = windows_of(cdir, rid)
        for p in P:
            q = p.get("class_value")
            if isinstance(p.get("q_ns"), int) and q in W:
                tgt = W[q][0] + 20_000
                dev = ((p["q_ns"] + off - tgt + H // 2) % H) - H // 2
                phase[(r0["point"], r0["mode"])].append(dev / 1e3)
    T = []
    for (pt, m), R in sorted(g.items(), key=lambda x: (sig(x[0][0]), MODES.index(x[0][1]))):
        byrun = defaultdict(list)
        for r in R:
            byrun[r["id"]].append(f(r["C_sent"]))
        c, h, n = mci([st.fmean([x for x in v if x is not None]) for v in byrun.values()])
        ph = phase.get((pt, m), [])
        T.append([sig(pt), m, n, fmt(c, h), fmt(mci([(f(r["hold_mean_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                  fmt(mci([(f(r["tx_to_rx_p99_ns"]) or 0) / 1e3 for r in R])[0], d=1),
                  fmt(st.fmean(ph), d=1) if ph else "-", fmt(st.pstdev(ph), d=1) if ph else "-"])
    cal = load_json(block_dir("B5_sync_pdv", cdir) / "calibration" / "B5_sync_pdv" / "calibration.json")
    out.table("B5_sync_pdv", ["PDV σ_us", "mode", "runs", "C_sent (95% CI)", "hold_mean_us", "tx_to_rx_p99_us",
                              "arrival phase error mean_us", "arrival phase sd_us"], T,
              "B5 — Synchronized talker with declared uplink PDV",
              "Talker launched on CLOCK_REALTIME (PTP) to arrive at window start + 20 us; PDV normal(3σ, σ), "
              "mean compensated, one draw per sub-stream (50 per class and run). Arrival phase measured at "
              "TasQueue (q_i) relative to the nominal target. Calibration (3 runs, sigma = 0): start latency "
              f"{(cal or {}).get('start_latency_us', float('nan')):.1f} us, run-to-run range "
              f"{(cal or {}).get('run_to_run_range_us', float('nan')):.1f} us, within-run IQR "
              f"{[round(r['iqr_us'], 1) for r in (cal or {}).get('per_run', [])]} us.")
    if plt:
        fig, ax = plt.subplots(figsize=(4.2, 2.6))
        for m in sorted({r["mode"] for r in rows}, key=MODES.index):
            pts = sorted({r["point"] for r in rows}, key=sig)
            ys, es = [], []
            for pt in pts:
                byrun = defaultdict(list)
                for r in g.get((pt, m), []):
                    byrun[r["id"]].append(f(r["C_sent"]))
                c, h, _ = mci([st.fmean([x for x in v if x is not None]) for v in byrun.values()])
                ys.append(c or 0)
                es.append(h or 0)
            ax.errorbar([sig(p) for p in pts], ys, yerr=es, marker="o", capsize=2, label=m, color=MODE_COLORS.get(m))
        ax.set_xlabel("uplink PDV σ (us)")
        ax.set_ylabel("C over sent")
        ax.set_ylim(0, 1.05)
        ax.legend(frameon=False, fontsize=7)
        savefig(plt, fig, out, "B5_sync_pdv")


def block_b7(cdir, out, plt, name="B7_best_effort",
             title="B7 — Best effort under a non-work-conserving calendar, 1 Gb/s policer"):
    rows = load_block(cdir, name)
    if not rows:
        return
    g = defaultdict(dict)
    for r in rows:
        g[(r["point"], r["mode"])][r["id"]] = r
    T = []
    for (pt, m), R in sorted(g.items(), key=lambda x: (int(x[0][0].replace("be", "")), MODES.index(x[0][1]))):
        cfg = load_json(run_dir(cdir, next(iter(R))) / "config.json") or {}
        dur = float(cfg.get("duration_s", 6))
        fb = int((cfg.get("background") or {}).get("frame_bytes", 512))
        thr = [(f(r["background_received_est"]) or 0) * fb * 8 / dur / 1e6 for r in R.values()]
        dlv = [100 * (f(r["background_received_est"]) or 0) / (f(r["background_sent"]) or 1) for r in R.values()]
        allrows = [x for x in rows if x["point"] == pt and x["mode"] == m]
        c, h, _ = mci([f(x["C_sent"]) for x in allrows])
        T.append([int(pt.replace("be", "")), m, len(R), fmt(*mci(thr)[:2], d=1), fmt(mci(dlv)[0], d=2),
                  fmt(c, h), int(sum(f(r.get("tas_queue_full_drops")) or 0 for r in R.values()))])
    out.table(name, ["BE offered_Mbps", "mode", "runs", "BE delivered_Mbps (95% CI)", "BE delivered_%",
                                 "C_sent reserved classes", "TasQueue full drops (all)"], T,
              title,
              "K=4: QFI1–3 reserved 250 us each, QFI4 best effort served only in the residual 250 us of each "
              "1 ms cycle; reserved classes carry only low-rate probes. Delivered rate from RETURN "
              "rx_packets_phy − probes over the 6 s run.")
    if plt:
        fig, ax = plt.subplots(figsize=(4.2, 2.6))
        for m in sorted({r["mode"] for r in rows}, key=MODES.index):
            pts = sorted([t for t in T if t[1] == m], key=lambda t: t[0])
            ax.plot([t[0] for t in pts], [float(str(t[3]).split("±")[0]) for t in pts], marker="o", label=m,
                    color=MODE_COLORS.get(m))
        top = max(t[0] for t in T)
        ax.plot([0, top], [0, top], ls=":", color="k", lw=0.8)
        ax.set_xlabel("BE offered (Mb/s)")
        ax.set_ylabel("BE delivered (Mb/s)")
        ax.legend(frameon=False, fontsize=7)
        savefig(plt, fig, out, name)


def block_b6(cdir, out, plt):
    rows = load_block(cdir, "B6_stock")
    if not rows:
        return
    e1 = [r for r in rows if r["point"] == "E1"]
    b1 = load_block(cdir, "B1_conformance")
    T = []
    for label, R in [("stock (unmodified OMEC)", e1)] + [(f"TAS-UPF {m}", [r for r in b1 if r["mode"] == m])
                                                       for m in ("passthrough", "tas")]:
        for q in sorted({r["session"] for r in R}):
            Rq = [r for r in R if r["session"] == q]
            c, h, n = mci([f(r["C_sent"]) for r in Rq])
            T.append([label, q, n, fmt(c, h), fmt(mci([(f(r["tx_to_rx_p50_ns"]) or 0) / 1e3 for r in Rq])[0], d=1),
                      fmt(mci([(f(r["tx_to_rx_p99_ns"]) or 0) / 1e3 for r in Rq])[0], d=1),
                      int(sum(f(r["lost_end_to_end"]) or 0 for r in Rq))])
    out.table("B6_stock_E1", ["UPF", "QFI", "reps", "C_sent (95% CI)", "tx_to_rx p50_us", "tx_to_rx p99_us", "lost"], T,
              "B6 — Stock OMEC UPF vs TAS-UPF at the E1 point",
              "Stock UPF has no gate: C is scored against the same application windows.")
    ind = [r for r in rows if r["point"] != "E1" and r["session"] == "1"]
    if ind:
        b3 = [r for r in load_block(cdir, "B3_industrial") if r["session"] == "1"]
        T = []
        for label, R in [("stock", ind)] + [(m, [r for r in b3 if r["mode"] == m]) for m in MODES[:4]]:
            if not R:
                continue
            T.append([label, len(R),
                      fmt(*mci([100 * (f(r["lost_end_to_end"]) or 0) / (f(r["sent"]) or 1) for r in R])[:2], d=4),
                      fmt(mci([f(r.get("deadline_miss_pct")) for r in R])[0], d=4),
                      fmt(mci([f(r.get("temporal_failure_pct")) for r in R])[0], d=4),
                      fmt(mci([(f(r["excess_p99_ns"]) or 0) / 1e3 for r in R])[0], d=1)])
        out.table("B6_stock_industrial", ["UPF/mode", "reps", "QFI1 loss_%", "deadline miss_%",
                                          "temporal failure_%", "excess p99_us"], T,
                  "B6 — Industrial case: stock UPF vs TAS-UPF modes")


B4_LOSS_TOL = 1e-3


def _b4_run_json(cdir, mode, fb, label):
    for pat in (f"runs/*B4_capacity*{mode}*{fb}B/{label}.json", f"runs/*{mode}*{fb}*/{label}.json"):
        g = sorted(cdir.glob(pat))
        if g:
            try:
                return json.load(open(g[0]))
            except (OSError, ValueError):
                return None
    return None


def block_b4(cdir, out, plt):
    """Capacity from the rate grid. The knee is the highest grid rate up to which
    every trial of every rate has loss <= B4_LOSS_TOL (default 1e-3) and TRex sent
    >= 98 % of the request. Losses below the knee are reported as a floor (they do
    not grow with rate: sporadic N3 RX drops and worker-stall late drops). Losses
    at and above the knee are split by cause from the per-step run JSON."""
    cdir = block_dir("B4_capacity", cdir)
    steps = cdir / "B4_capacity_steps.csv"
    if not steps.exists():
        return
    S = list(csv.DictReader(open(steps)))
    cap = {}
    if (cdir / "B4_capacity.csv").exists():
        cap = {(r["mode"], int(r["frame_bytes"])): r for r in csv.DictReader(open(cdir / "B4_capacity.csv"))}
    groups = defaultdict(lambda: defaultdict(list))
    for x in S:
        groups[(int(x["frame_bytes"]), x["mode"])][float(x["mpps_requested"])].append(x)
    T, C, G = [], [], {}
    for (fb, m) in sorted(groups, key=lambda k: (k[0], MODES.index(k[1]) if k[1] in MODES else 99)):
        g = groups[(fb, m)]
        rates = sorted(g)
        knee, first_lossy, gen_lim = None, None, None
        for r in rates:
            tr = g[r]
            if any(f(x["achieved_mpps"]) < 0.98 * r for x in tr):
                gen_lim = gen_lim or r
                break
            if max(f(x["loss"]) for x in tr) <= B4_LOSS_TOL:
                knee = r
            else:
                first_lossy = r
                break
        below = [f(x["loss"]) for r in rates if knee is not None and r <= knee for x in g[r]]
        dur = {}
        cause = {}
        for r in rates:
            for x in g[r]:
                j = _b4_run_json(cdir, m, fb, x["label"]) or {}
                d = f(j.get("duration_s")) or 6.0
                dur.setdefault(r, []).append(f(x["received"]) / d / 1e6)
                t = (j.get("upf_delta") or {}).get("tas", {}) or {}
                c = cause.setdefault(r, defaultdict(float))
                c["sent"] += f(x["sent"]) or 0
                c["lost"] += max(0.0, (f(x["sent"]) or 0) - (f(x["received"]) or 0))
                c["n3"] += f(x["n3_inc_dropped"]) or 0
                c["full"] += f(t.get("queue_full_drops")) or 0
                c["late"] += f(t.get("late_drops")) or 0
        good = {r: sum(v) / len(v) for r, v in dur.items()}
        peak_r = max(good, key=good.get)
        top = rates[-1]
        collapse = good[top] < 0.1 * good[peak_r]
        sh_i = f(cap.get((m, fb), {}).get("tasQueue_cycle_share_idle"))
        sh_k = [f(x.get("tasQueue_cycle_share")) for x in g.get(knee, [])] if knee is not None else []
        sh_k = [v for v in sh_k if v is not None]
        T.append([fb, m, fmt(knee, d=2) if knee is not None else "< grid min",
                  fmt(knee * fb * 8 / 1e3, d=2) if knee else "-",
                  fmt(first_lossy, d=2) if first_lossy else ("TRex limit" if gen_lim else "none in grid"),
                  f"{st.median(below):.1e} / {max(below):.1e}" if below else "-",
                  fmt(good[peak_r], d=2), fmt(good[top], d=3) + (" (collapse)" if collapse else ""),
                  fmt(100 * sh_i, d=1) if sh_i is not None else "-",
                  fmt(100 * st.mean(sh_k), d=1) if sh_k else "-"])
        for r in rates:
            c = cause[r]
            if c["lost"] / max(c["sent"], 1) > B4_LOSS_TOL:
                L = c["lost"] or 1
                C.append([fb, m, r, f"{c['lost'] / c['sent']:.2e}", fmt(100 * c["n3"] / L, d=1),
                          fmt(100 * c["full"] / L, d=1), fmt(100 * c["late"] / L, d=1),
                          fmt(100 * max(0.0, L - c["n3"] - c["full"] - c["late"]) / L, d=1)])
        G[(fb, m)] = (rates, [good[r] for r in rates], [max(max(f(x["loss"]) for x in g[r]), 1e-7) for r in rates])
    out.table("B4_capacity", ["frame_B", "mode", "knee Mpps (1 core)", "knee Gb/s", "first lossy Mpps",
                              "loss floor below knee, median / max", "peak delivered Mpps",
                              "delivered at top offered rate Mpps", "RunTask share of worker cycles, idle_%",
                              "RunTask share at knee_%"], T,
              "B4 — Per-core capacity without the policer, and RunTask CPU share",
              f"Grid of offered rates, 2 trials × 6 s each. Knee = highest grid rate up to which every trial has "
              f"loss ≤ {B4_LOSS_TOL:g} and TRex sent ≥ 98 % of the request. The floor below the knee does not grow "
              f"with rate (sporadic N3 RX drops and worker-stall late drops). 'collapse' = delivered rate at the "
              f"top offered rate below 10 % of the peak. RunTask share = tasQueue task cycles over all task cycles "
              f"of the single busy-polling BESS worker.")
    if C:
        out.table("B4_loss_causes", ["frame_B", "mode", "offered Mpps", "loss", "N3 RX drop_%",
                                     "TasQueue queue full_%", "TasQueue late drop_%", "other_%"], C,
                  f"B4 — Where packets are lost above the knee (rates with loss > {B4_LOSS_TOL:g})",
                  "Shares of lost packets, summed over trials. N3 RX drop = port inc_dropped on the UPF N3 port; "
                  "TasQueue counters from the module; other = remainder (pipeline before TasQueue or return path).")
    if plt and G:
        sizes = sorted({k[0] for k in G})
        fig, axs = plt.subplots(2, len(sizes), figsize=(2.6 * len(sizes), 4.2), sharex="col", squeeze=False)
        for i, fb in enumerate(sizes):
            for m in MODES:
                if (fb, m) not in G:
                    continue
                xs, gd, ls = G[(fb, m)]
                axs[0][i].plot(xs, gd, marker="o", ms=3, label=m, color=MODE_COLORS.get(m))
                axs[1][i].plot(xs, ls, marker="o", ms=3, label=m, color=MODE_COLORS.get(m))
            lim = max(max(G[k][0]) for k in G if k[0] == fb)
            axs[0][i].plot([0, lim], [0, lim], ls=":", color="0.5", lw=0.8)
            axs[0][i].set_title(f"{fb} B", fontsize=8)
            axs[1][i].set_yscale("log")
            axs[1][i].axhline(B4_LOSS_TOL, ls=":", color="k", lw=0.8)
            axs[1][i].set_xlabel("offered Mpps")
        axs[0][0].set_ylabel("delivered Mpps")
        axs[1][0].set_ylabel("loss (worst trial)")
        axs[0][0].legend(frameon=False, fontsize=6)
        savefig(plt, fig, out, "B4_capacity_loss_vs_rate")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("campaign", type=Path, nargs="+",
                    help="campaign dir(s), oldest first; a block is read from the last dir that has it")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--no-figures", action="store_true")
    ap.add_argument("--include-b5", action="store_true",
                    help="also summarize the B5 synchronized-talker runs (the traffic generator could not "
                         "phase-lock them; the paper uses the emulation in revision_figures.py instead)")
    ap.add_argument("--b4-loss-tol", type=float, default=1e-3,
                    help="B4 knee criterion: max loss per trial (default 1e-3)")
    a = ap.parse_args()
    global B4_LOSS_TOL
    B4_LOSS_TOL = a.b4_loss_tol
    CAMPAIGNS.extend(c.resolve() for c in a.campaign)
    cdir = CAMPAIGNS[0]
    out = Out((a.out or CAMPAIGNS[-1] / "analysis").resolve())
    plt = None if a.no_figures else plt_or_none()
    if plt is None and not a.no_figures:
        print("matplotlib not available: tables only", file=sys.stderr)
    state = load_json(cdir / "state.json") or {}
    out.text(f"Campaigns {', '.join('`' + c.name + '`' for c in CAMPAIGNS)} — first one: completed {len(state.get('completed', []))}/{state.get('planned', '?')}, "
             f"failed {len(state.get('failed', {}))}, git {state.get('git', '?')[:10]}")
    b7b = lambda c, o, p: block_b7(c, o, p, "B7b_best_effort_nopol",
                                   "B7b — Best effort above the residual-window capacity, no policer")
    b7b.__name__ = "block_b7b"
    blocks = [block_b1, block_b2, block_b3, block_b7, b7b, block_b6, block_b4]
    if a.include_b5:
        blocks.insert(3, block_b5)
    for fn in blocks:
        try:
            fn(cdir, out, plt)
            print("ok", fn.__name__)
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            out.text(f"**{fn.__name__} failed: {exc}**")
    out.save()
    print(out.base / "summary.md")


if __name__ == "__main__":
    main()
