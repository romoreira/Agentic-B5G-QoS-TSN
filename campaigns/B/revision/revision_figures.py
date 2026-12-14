#!/usr/bin/env python3
"""Paper figures and tables for the COMCOM-D-26-04130 revision that
analyze_revision.py does not produce.

  fig_conformance_theta  (a) C over sent per class and mode, unmodified UPF
                         included, with the uniform-phase reference f_c;
                         (b) sensitivity C(theta) of the fixed alignment
                         offset (R1-M2c, R1-M2d).
  fig_phase_map_pdv      (a) measured hold in TasQueue as a function of the
                         arrival phase relative to the class window (B1, TAS);
                         (b) phase-locked talker with declared uplink PDV,
                         emulated on the measured per-packet distributions
                         (R1-M4d, R1-m16).

Tables (CSV + Markdown in <out>/summary_extra.md):
  C_theta.csv, phase_map_bins.csv, pdv_emulation.csv, b3_qfi1_hold.csv

Usage (node-ue, same campaign dirs as analyze_revision.py, oldest first):
  python3 revision_figures.py results/revision/revision_20261211T131031Z \\
      results/revision/revision_20261211T200238Z [--out DIR]
"""

import argparse
import csv
import math
import random
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_revision as ar  # noqa: E402

MODES = ["stock", "passthrough", "drain", "strict", "tas"]
LABEL = {"stock": "unmodified UPF", "passthrough": "passthrough", "drain": "queue-drain",
         "strict": "strict priority", "tas": "TAS-UPF"}
SIGMAS_US = [0, 10, 25, 50, 100, 200]
TARGET_OFFSET_US = 20.0      # same target as the B5 talker: window start + 20 us
N_EMU = int(__import__("os").environ.get("N_EMU", 200_000))             # emulated packets per class and sigma
SEED = 26041300


def is_int(x):
    return isinstance(x, int)


def class_of(p):
    q = p.get("class_value")
    if not is_int(q):
        q = p.get("session")
    return q if is_int(q) else None


def run_packets(cdir, rows, fallback_windows=None):
    """Yield (mode, run_id, windows, H, packets) for every valid run in rows."""
    seen = set()
    for r in rows:
        rid = r["id"]
        if rid in seen:
            continue
        seen.add(rid)
        P = ar.packets(cdir, rid)
        if not P:
            continue
        W, H, off = ar.windows_of(cdir, rid)
        if not W and fallback_windows:
            W, H, off = fallback_windows
        yield r["mode"], rid, W, H, off, P


# ------------------------------------------------------------ conformance

def conformance_theta(cdir, b1, b6, out, plt):
    fallback = None
    data = defaultdict(list)          # mode -> list of (class, rx_ns or None, W, H)
    for mode, rid, W, H, off, P in run_packets(cdir, b1):
        fallback = fallback or (W, H, off)
        for p in P:
            q = class_of(p)
            if q in W and is_int(p.get("tx_ns")):
                data[mode].append((q, p["rx_ns"] if is_int(p.get("rx_ns")) else None, W[q], H, off))
    e1 = [r for r in b6 if r.get("point") == "E1"]
    for mode, rid, W, H, off, P in run_packets(cdir, e1, fallback):
        for p in P:
            q = class_of(p)
            if q in W and is_int(p.get("tx_ns")):
                data["stock"].append((q, p["rx_ns"] if is_int(p.get("rx_ns")) else None, W[q], H, off))
    if not data:
        print("conformance: no packets found")
        return
    # C(theta): theta in us, fine grid near 0, coarse beyond
    grid = sorted(set(list(range(-50, 51, 1)) + list(range(-500, 501, 10))))
    rows = []
    for m in [x for x in MODES if x in data]:
        D = data[m]
        for th in grid:
            ok = 0
            for q, rx, (a, b), H, off in D:
                if rx is not None and a <= (rx + off - th * 1000) % H < b:
                    ok += 1
            rows.append([m, th, ok / len(D)])
    with open(out.base / "tables" / "C_theta.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["mode", "theta_us", "C_sent"])
        w.writerows(rows)
    best = {}
    for m in {r[0] for r in rows}:
        mr = [r for r in rows if r[0] == m]
        c0 = next(r[2] for r in mr if r[1] == 0)
        top = max(mr, key=lambda r: r[2])
        near = [r for r in mr if abs(r[1]) <= 50]
        band = [r[1] for r in near if r[2] >= c0 - 0.01]
        best[m] = (c0, top[1], top[2], min(band) if band else None, max(band) if band else None)
    out.md += ["## C(theta) — sensitivity of the fixed alignment offset (R1-M2d)", "",
               "theta = 0 is the value used in every run (PTP-disciplined CLOCK_REALTIME on both hosts). "
               "'band' = theta range within ±50 us where C stays within 0.01 of C(0).", "",
               "| mode | C(0) | argmax theta_us | C max | band_us |", "|---|---|---|---|---|"]
    for m in [x for x in MODES if x in best]:
        c0, tb, cb, lo, hi = best[m]
        out.md.append(f"| {m} | {c0:.3f} | {tb} | {cb:.3f} | [{lo}, {hi}] |")
    out.md.append("")
    # per-class C at theta = 0 for panel (a), CI over runs from the block rows
    if not plt:
        return
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.2, 2.6), gridspec_kw={"width_ratios": [1.15, 1]})
    allrows = {"stock": e1, **{m: [r for r in b1 if r["mode"] == m] for m in MODES[1:]}}
    modes = [m for m in MODES if allrows.get(m)]
    qs = sorted({int(r["session"]) for r in b1})
    wbar = 0.8 / len(qs)
    for i, q in enumerate(qs):
        ys, es = [], []
        for m in modes:
            c, h, _ = ar.mci([ar.f(r["C_sent"]) for r in allrows[m] if int(r["session"]) == q])
            ys.append(c or 0)
            es.append(h or 0)
        ax1.bar([j + (i - (len(qs) - 1) / 2) * wbar for j in range(len(modes))], ys, wbar, yerr=es, capsize=2,
                label=f"QFI {q}", color=["#9ecae1", "#4292c6", "#08519c"][i % 3])
    W0 = (fallback or ({}, 1, 0))[0]
    H0 = (fallback or ({}, 1_000_000, 0))[1]
    if W0:
        fc = st.fmean((b - a) / H0 for a, b in W0.values())
        ax1.axhline(fc, ls="--", color="k", lw=0.8)
        ax1.text(len(modes) - 0.5, fc + 0.02, r"$f_c$ (uniform phases)", ha="right", fontsize=7)
    ax1.set_xticks(range(len(modes)), [LABEL[m] for m in modes], rotation=20, ha="right", fontsize=7)
    ax1.set_ylabel(r"$C$ (over sent)")
    ax1.set_ylim(0, 1.08)
    ax1.legend(frameon=False, fontsize=7, ncol=3, loc="upper left")
    ax1.set_title("(a)", fontsize=8)
    for m in modes:
        mr = sorted([r for r in rows if r[0] == m and abs(r[1]) <= 50], key=lambda r: r[1])
        ax2.plot([r[1] for r in mr], [r[2] for r in mr], label=LABEL[m], color=ar.MODE_COLORS.get(m),
                 lw=1.6 if m == "tas" else 1.0)
    ax2.axvline(0, ls=":", color="k", lw=0.8)
    ax2.set_xlabel(r"alignment offset $\theta$ ($\mu$s)")
    ax2.set_ylabel(r"$C(\theta)$")
    ax2.set_ylim(0, 1.08)
    ax2.legend(frameon=False, fontsize=6)
    ax2.set_title("(b)", fontsize=8)
    fig.tight_layout()
    ar.savefig(plt, fig, out, "fig_conformance_theta")


# ------------------------------------------------------------- phase map

def phase_map_pdv(cdir, b1, out, plt):
    pts = defaultdict(list)       # class -> (x_us, hold_us)
    dsw, d_tas, d_pt = [], [], []
    win = {}
    Hns = 1_000_000
    for mode, rid, W, H, off, P in run_packets(cdir, b1):
        Hns = H
        for p in P:
            q = class_of(p)
            if q not in W or not all(is_int(p.get(k)) for k in ("q_ns", "r_ns")):
                continue
            a, b = W[q]
            win[q] = (a, b)
            x = (p["q_ns"] + off - a) % H            # arrival phase relative to own window start
            hold = p["r_ns"] - p["q_ns"]
            gate = 0 if x < (b - a) else H - x
            if mode == "tas":
                pts[q].append((x / 1e3, hold / 1e3))
                dsw.append(hold - gate)
                if is_int(p.get("rx_ns")):
                    d_tas.append(p["rx_ns"] - p["r_ns"])
            elif mode == "passthrough" and is_int(p.get("rx_ns")):
                d_pt.append(p["rx_ns"] - p["q_ns"])
    if not pts or not d_tas or not d_pt:
        print("phase map: B1 per-packet q/r/rx not found")
        return
    T = Hns / 1e3
    # binned map
    bins = 50
    brows = []
    for q in sorted(pts):
        w = (win[q][1] - win[q][0]) / 1e3
        by = defaultdict(list)
        for x, h in pts[q]:
            by[min(bins - 1, int(x / T * bins))].append(h)
        for k in sorted(by):
            xc = (k + 0.5) * T / bins
            model = 0.0 if xc < w else T - xc
            brows.append([q, round(xc, 1), len(by[k]), round(st.median(by[k]), 2),
                          round(sorted(by[k])[int(0.99 * (len(by[k]) - 1))], 2), round(model, 1)])
    with open(out.base / "tables" / "phase_map_bins.csv", "w", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["qfi", "phase_rel_window_start_us", "packets", "hold_median_us", "hold_p99_us", "model_us"])
        wr.writerows(brows)
    inw = [h - 0 for q in pts for x, h in pts[q] if x < (win[q][1] - win[q][0]) / 1e3]
    # emulation
    rng = random.Random(SEED)
    erows = []
    for sigma in SIGMAS_US:
        acc = {"tas": [0, 0], "passthrough": [0, 0]}
        holds, late_full = [], 0
        for q in sorted(win):
            a, b = win[q]
            w = (b - a)
            for _ in range(N_EMU):
                e = 0.0
                if sigma:
                    while True:
                        e = rng.gauss(0.0, sigma)
                        if abs(e) <= 3 * sigma:
                            break
                x = (TARGET_OFFSET_US + e) * 1000.0
                xm = x % Hns
                gate = 0.0 if xm < w else Hns - xm
                hold = gate + rng.choice(dsw)
                rx_tas = (x + hold + rng.choice(d_tas)) % Hns
                rx_pt = (x + rng.choice(d_pt)) % Hns
                acc["tas"][0] += rx_tas < w
                acc["passthrough"][0] += rx_pt < w
                acc["tas"][1] += 1
                acc["passthrough"][1] += 1
                holds.append(hold / 1e3)
                late_full += x >= w            # arrived after its own window closed
        holds.sort()
        erows.append([sigma, round(acc["passthrough"][0] / acc["passthrough"][1], 4),
                      round(acc["tas"][0] / acc["tas"][1], 4), round(st.fmean(holds), 2),
                      round(holds[int(0.99 * (len(holds) - 1))], 2),
                      round(100 * late_full / len(holds), 3)])
    with open(out.base / "tables" / "pdv_emulation.csv", "w", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["pdv_sigma_us", "C_passthrough", "C_tas", "hold_mean_us", "hold_p99_us", "missed_own_window_pct"])
        wr.writerows(erows)
    q99 = lambda v: sorted(v)[int(0.99 * (len(v) - 1))]  # noqa: E731
    out.md += ["## Phase map — hold vs arrival phase (B1, TAS) (R1-M4d, m16, m22)", "",
               f"Packets arriving inside their own window: n = {len(inw)}, hold median "
               f"{st.median(inw):.2f} us, p99 {q99(inw):.2f} us. δ_sw over all TAS packets: median "
               f"{st.median(dsw) / 1e3:.2f} us, p99 {q99(dsw) / 1e3:.2f} us. "
               f"release→RX (TAS) median {st.median(d_tas) / 1e3:.2f} us; TasQueue→RX (passthrough) median "
               f"{st.median(d_pt) / 1e3:.2f} us.", "",
               "## Phase-locked talker + declared uplink PDV, emulated on the measured distributions", "",
               f"Arrival = window start + {TARGET_OFFSET_US:g} us + N(0, σ) truncated at ±3σ; TAS hold = gate wait "
               f"+ δ_sw drawn from B1; downstream delay drawn from B1 (release→RX for TAS, TasQueue→RX for "
               f"passthrough); {N_EMU} packets per class and σ. missed own window = arrivals after the window end, "
               f"held to the next cycle (hold up to D_c = T - w_c).", "",
               "| σ_us | C passthrough | C TAS | TAS hold mean_us | TAS hold p99_us | missed own window_% |",
               "|---|---|---|---|---|---|"]
    out.md += [f"| {r[0]} | {r[1]:.4f} | {r[2]:.4f} | {r[3]:.2f} | {r[4]:.2f} | {r[5]:.3f} |" for r in erows]
    out.md.append("")
    if not plt:
        return
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.2, 2.6))
    cols = ["#9ecae1", "#4292c6", "#08519c"]
    for i, q in enumerate(sorted(pts)):
        v = pts[q]
        if len(v) > 4000:
            v = random.Random(q).sample(v, 4000)
        ax1.scatter([x for x, _ in v], [h for _, h in v], s=2, alpha=0.35, color=cols[i % 3], label=f"QFI {q}",
                    rasterized=True)
    w0 = st.fmean((b - a) / 1e3 for a, b in win.values())
    xs = [i * T / 400 for i in range(401)]
    ax1.plot(xs, [0 if x < w0 else T - x for x in xs], color="k", lw=0.9, label="gate model")
    ax1.set_xlabel(r"arrival phase from own window start ($\mu$s)")
    ax1.set_ylabel(r"hold in TasQueue ($\mu$s)")
    ax1.legend(frameon=False, fontsize=6, markerscale=4)
    ax1.set_title("(a)", fontsize=8)
    s = [r[0] for r in erows]
    ax2.plot(s, [r[1] for r in erows], marker="o", ms=3, color=ar.MODE_COLORS["passthrough"], label="C passthrough")
    ax2.plot(s, [r[2] for r in erows], marker="o", ms=3, color=ar.MODE_COLORS["tas"], label="C TAS-UPF")
    ax2.set_xlabel(r"uplink PDV $\sigma$ ($\mu$s)")
    ax2.set_ylabel(r"$C$")
    ax2.set_ylim(0, 1.05)
    ax3 = ax2.twinx()
    ax3.plot(s, [r[3] for r in erows], ls="--", marker="s", ms=3, color="#d98c3a", label="TAS mean hold")
    ax3.set_ylabel(r"mean hold ($\mu$s)")
    h1, l1 = ax2.get_legend_handles_labels()
    h2, l2 = ax3.get_legend_handles_labels()
    ax2.legend(h1 + h2, l1 + l2, frameon=False, fontsize=6, loc="center right")
    ax2.set_title("(b)", fontsize=8)
    fig.tight_layout()
    ar.savefig(plt, fig, out, "fig_phase_map_pdv")


def b3_hold(b3, out):
    R = [r for r in b3 if str(r.get("session")) == "1"]
    T = []
    for m in [x for x in MODES if any(r["mode"] == x for r in R)]:
        v = [(ar.f(r.get("hold_mean_ns")) or 0) / 1e3 for r in R if r["mode"] == m]
        c, h, n = ar.mci(v)
        T.append([m, n, f"{c:.1f}" if c is not None else "-", f"{h:.1f}" if h is not None else "-"])
    if not T:
        return
    with open(out.base / "tables" / "b3_qfi1_hold.csv", "w", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["mode", "reps", "QFI1_hold_mean_us", "ci95_us"])
        wr.writerows(T)
    out.md += ["## B3 — QFI1 mean hold in TasQueue vs Eq. 16 (383 us for a 125 us window, T = 1 ms) (R1-m20)", "",
               "| mode | reps | QFI1 hold mean_us | ±95% CI |", "|---|---|---|---|"]
    out.md += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in T]
    out.md.append("")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("campaign", type=Path, nargs="+")
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    ar.CAMPAIGNS.extend(c.resolve() for c in a.campaign)
    cdir = ar.CAMPAIGNS[0]
    base = (a.out or ar.CAMPAIGNS[-1] / "analysis").resolve()
    out = ar.Out(base)
    out.md = ["# Revision — extra figures and tables (revision_figures.py)", ""]
    plt = ar.plt_or_none()
    b1 = ar.load_block(cdir, "B1_conformance")
    b6 = ar.load_block(cdir, "B6_stock")
    b3 = ar.load_block(cdir, "B3_industrial")
    for name, fn in (("conformance_theta", lambda: conformance_theta(cdir, b1, b6, out, plt)),
                     ("phase_map_pdv", lambda: phase_map_pdv(cdir, b1, out, plt)),
                     ("b3_hold", lambda: b3_hold(b3, out))):
        try:
            fn()
            print("ok", name)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAILED", name, e)
    (base / "summary_extra.md").write_text("\n".join(out.md) + "\n")
    print(base / "summary_extra.md")


if __name__ == "__main__":
    main()
