#!/usr/bin/env python3
"""Builds a small synthetic campaign in the runner's on-disk format and runs
analyze_revision.py on it. Checks that every block produces its tables,
figures and summary without errors, and that statistics are sane."""

import csv
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REV = HERE.parent
W = {1: (0, 333_000), 2: (333_000, 666_000), 3: (666_000, 1_000_000)}
H = 1_000_000
T0 = 1_765_400_000_000_000_000


def sched(k=3, first=None, be=False):
    if first:
        cls = [{"qfi": 1, "window_start_ns": 0, "window_end_ns": first, "best_effort": False}]
        step = (H - first) // (k - 1)
        for i in range(2, k + 1):
            a = first + (i - 2) * step
            cls.append({"qfi": i, "window_start_ns": a, "window_end_ns": a + step, "best_effort": False})
    else:
        n = k - 1 if be else k
        step = 250_000 if be else H // k
        cls = [{"qfi": i, "window_start_ns": (i - 1) * step, "window_end_ns": i * step, "best_effort": False}
               for i in range(1, n + 1)]
        if be:
            cls.append({"qfi": k, "window_start_ns": 0, "window_end_ns": 0, "best_effort": True})
    return {"hyperperiod_ns": H, "phase_offset_ns": 0, "classes": cls}


def make_run(cdir, rid, block, point, mode, rep, sessions, n, rng, schedule, extra_cfg=None, lose=0, deadline=None):
    rdir = cdir / "runs" / rid
    rdir.mkdir(parents=True)
    win = {c["qfi"]: (c["window_start_ns"], c["window_end_ns"]) for c in schedule["classes"] if not c["best_effort"]}
    rows, per = [], []
    for s in sessions:
        a, b = win[s]
        stats = {"sent": 0, "rx": 0, "inw": 0, "hold": [], "lat": []}
        for i in range(n):
            pid = (s << 26) | ((i % 20) << 20) | (i // 20)
            tx = T0 + i * 10_000_000 + rng.randint(0, 999_999)
            q = tx + 285_000
            if mode == "tas":
                ph = q % H
                hold = 0 if a <= ph < b else (a - ph) % H
                hold += rng.randint(1_000, 6_000)
            elif mode in ("passthrough", "stock"):
                hold = 0
            else:
                hold = rng.randint(1_000, 9_000)
            r = q + hold
            rx = r + 8_000 + rng.randint(0, 2_000)
            lost = i < lose
            ev = {"passthrough": "passthrough", "stock": ""}.get(mode, "released")
            rxph = (rx % H) if not lost else ""
            inw = int(a <= rx % H < b) if not lost else ""
            stats["sent"] += 1
            if not lost:
                stats["rx"] += 1
                stats["inw"] += inw
                stats["lat"].append(rx - tx)
            stats["hold"].append(hold)
            rows.append({"probe_id": pid, "session": s, "class_value": s if mode != "stock" else "",
                         "event": ev, "tx_ns": tx, "q_ns": q if mode != "stock" else "",
                         "r_ns": r if mode != "stock" else "", "rx_ns": "" if lost else rx,
                         "q_phase_ns": q % H, "r_phase_ns": r % H, "rx_phase_ns": rxph,
                         "r_in_window": int(a <= r % H < b), "rx_in_window": inw,
                         "hold_ns": hold if mode != "stock" else "",
                         "release_to_rx_ns": "" if lost or mode == "stock" else rx - r,
                         "tx_to_rx_ns": "" if lost else rx - tx})
        lat = sorted(stats["lat"])
        ps = {"session": s, "sent": stats["sent"], "received": stats["rx"],
              "lost_end_to_end": stats["sent"] - stats["rx"], "lost_before_tasqueue": 0,
              "C_sent": stats["inw"] / stats["sent"], "C_received": stats["inw"] / max(1, stats["rx"]),
              "ev_released": n, "ev_drop_queue_full": 0, "ev_drop_late": 0, "ev_drop_unknown_class": 0,
              "hold_mean_ns": sum(stats["hold"]) / n, "hold_p99_ns": max(stats["hold"]),
              "tx_to_rx_p50_ns": lat[len(lat) // 2], "tx_to_rx_p99_ns": lat[-1],
              "release_to_rx_p50_ns": 9000, "excess_p99_ns": lat[-1] - lat[0], "excess_max_ns": lat[-1] - lat[0],
              "rx_gap_cv": 1.0}
        if deadline:
            miss = sum(x > deadline * 1000 for x in lat)
            ps["deadline_miss_pct"] = 100 * miss / n
            ps["temporal_failure_pct"] = 100 * (miss + n - stats["rx"]) / n
        per.append(ps)
    with open(rdir / "per_session.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=sorted({k for p in per for k in p}))
        w.writeheader()
        w.writerows(per)
    with open(rdir / "packets.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    (rdir / "snapshot.json").write_text(json.dumps({"get_schedule": schedule}))
    cfg = {"mode": mode, "block": block, "point": point, "rep": rep, "duration_s": 6,
           "deadline_us": deadline, **(extra_cfg or {})}
    (rdir / "config.json").write_text(json.dumps(cfg))
    return per


def append(cdir, block, rid, point, mode, rep, per, bg_sent=0, bg_rx=0):
    path = cdir / f"{block}.csv"
    base = {"id": rid, "point": point, "mode": mode, "rep": rep, "seed": 1000 * rep, "valid": True,
            "background_sent": bg_sent, "background_received_est": bg_rx, "upf_sink_drops": 3,
            "upf_sinks_nonzero": json.dumps({"qosMeasureFail": 3}), "tas_queue_full_drops": 0,
            "tas_late_drops": 0, "return_rx_discards": 0, "rx_out_of_buffer": 0, "tcpdump_kernel_drops": 0}
    rows = [{**base, **p} for p in per]
    fields = list(base) + sorted({k for p in per for k in p}, key=lambda k: list(per[0]).index(k) if k in per[0] else 99)
    new = not path.exists()
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def md_lines(c):
    return (c / "analysis/summary.md").read_text().splitlines()


def main():
    rng = random.Random(3)
    with tempfile.TemporaryDirectory() as td:
        c = Path(td) / "revision_test"
        (c / "runs").mkdir(parents=True)
        (c / "state.json").write_text(json.dumps({"planned": 10, "completed": ["x"], "failed": {}, "git": "abc"}))
        i = 0
        modes = ["passthrough", "drain", "strict", "tas"]
        for rep in (1, 2, 3):
            for m in modes:
                rid = f"{i:04d}__B1_conformance__E1__{m}__rep{rep:02d}"; i += 1
                append(c, "B1_conformance", rid, "E1", m, rep,
                       make_run(c, rid, "B1", "E1", m, rep, [1, 2, 3], 200, rng, sched(), lose=1 if m == "drain" else 0))
                for pt in ("T500", "rho0.9"):
                    rid = f"{i:04d}__B2_operating_points__{pt}__{m}__rep{rep:02d}"; i += 1
                    append(c, "B2_operating_points", rid, pt, m, rep,
                           make_run(c, rid, "B2", pt, m, rep, [1, 2, 3], 100, rng, sched()), 10000, 9990)
                sch = sched(32, first=125_000)
                rid = f"{i:04d}__B3_industrial__K32__{m}__rep{rep:02d}"; i += 1
                append(c, "B3_industrial", rid, "K32_rho1.05", m, rep,
                       make_run(c, rid, "B3", "K32", m, rep, [1], 300, rng, sch, lose=2, deadline=2000), 100000, 99000)
                meta = {"spec": {"background": {"model": "onoff", "seed": 1000 * rep, "on_ms": 20, "off_ms": 20,
                                                "sessions": list(range(3, 33))}}}
                (c / "runs" / rid / "meta.json").write_text(json.dumps(meta))
            for m in ("passthrough", "tas"):
                for pt in ("sigma0", "sigma50"):
                    rid = f"{i:04d}__B5_sync_pdv__{pt}__{m}__rep{rep:02d}"; i += 1
                    append(c, "B5_sync_pdv", rid, pt, m, rep, make_run(c, rid, "B5", pt, m, rep, [1, 2, 3], 100, rng, sched()))
                for pt in ("be100", "be500"):
                    rid = f"{i:04d}__B7_best_effort__{pt}__{m}__rep{rep:02d}"; i += 1
                    off = int(pt[2:]) * 1e6 * 6 / (512 * 8)
                    append(c, "B7_best_effort", rid, pt, m, rep,
                           make_run(c, rid, "B7", pt, m, rep, [1, 2, 3], 50, rng, sched(4, be=True),
                                    {"background": {"frame_bytes": 512}}),
                           int(off), int(off * (1 if m == "passthrough" else 0.25)))
            rid = f"{i:04d}__B6_stock__E1__stock__rep{rep:02d}"; i += 1
            append(c, "B6_stock", rid, "E1", "stock", rep, make_run(c, rid, "B6", "E1", "stock", rep, [1, 2, 3], 200, rng, sched()))
            rid = f"{i:04d}__B6_stock__K32_rho1.05__stock__rep{rep:02d}"; i += 1
            append(c, "B6_stock", rid, "K32_rho1.05", "stock", rep,
                   make_run(c, rid, "B6", "K32", "stock", rep, [1], 300, rng, sched(32, first=125_000), lose=3, deadline=2000))
        with open(c / "B4_capacity.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "mode", "frame_bytes", "lossless_mpps", "first_lossy_mpps", "generator_limit_mpps",
                        "tasQueue_cycle_share_idle", "tasQueue_cycle_share_at_lossless", "tasQueue_cpp_at_lossless", "grid"])
            for fb in (78, 512):
                for m in modes:
                    w.writerow([f"cap_{m}_{fb}", m, fb, 1.0 if m != "tas" else 0.75, 1.5, "", 0.4, 0.6, 300, "[]"])
        with open(c / "B4_capacity_steps.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "mode", "frame_bytes", "label", "mpps_requested", "achieved_mpps", "sent", "received",
                        "loss", "n3_inc_dropped", "tasQueue_cycle_share", "tasQueue_cpp", "n3_rx_cycle_share"])
            for fb in (78, 512):
                for m in modes:
                    for r in (0.01, 0.5, 1.0, 1.5):
                        w.writerow([f"cap_{m}_{fb}", m, fb, "x", r, r, 100, 100, 0 if r < 1.5 else 0.02, 0, 0.5, 300, 0.2])
        c2 = Path(td) / "revision_rerun"
        (c2 / "runs").mkdir(parents=True)
        for rep in (1, 2):
            for m in ("passthrough", "tas"):
                for pt in ("be1000", "be4000"):
                    rid = f"{i:04d}__B7b_best_effort_nopol__{pt}__{m}__rep{rep:02d}"; i += 1
                    off = int(pt[2:]) * 1e6 * 6 / (512 * 8)
                    append(c2, "B7b_best_effort_nopol", rid, pt, m, rep,
                           make_run(c2, rid, "B7b", pt, m, rep, [1, 2, 3], 50, rng, sched(4, be=True),
                                    {"background": {"frame_bytes": 512}}),
                           int(off), int(off * (1 if m == "passthrough" else 0.5)))
        q = subprocess.run([sys.executable, str(REV / "revision_figures.py"), str(c), str(c2), "--out",
                            str(Path(td) / "extra")], capture_output=True, text=True)
        print(q.stdout[-800:], q.stderr[-2000:])
        assert q.returncode == 0 and "FAILED" not in q.stdout, "revision_figures.py failed"
        for fn in ("fig_conformance_theta.pdf", "fig_phase_map_pdv.pdf"):
            assert (Path(td) / "extra" / "figures" / fn).exists(), fn
        ex = (Path(td) / "extra" / "summary_extra.md").read_text()
        for key in ("C(theta)", "Phase map", "Phase-locked talker", "B3 — QFI1 mean hold"):
            assert key in ex, key
        print(ex[:3000])
        p = subprocess.run([sys.executable, str(REV / "analyze_revision.py"), str(c), str(c2), "--out",
                            str(c / "analysis")], capture_output=True, text=True)
        print(p.stdout[-800:], p.stderr[-2000:])
        ind = [l for l in md_lines(c) if l.startswith("| stock | 3 |")]
        if not ind or "| - |" in ind[0]:
            print("TEST FAILURE: B6 industrial deadline columns not recovered", ind)
            sys.exit(1)
        if p.returncode != 0 or "_b" in (c / "analysis/summary.md").read_text().split("failed:")[0][-30:] or "** block_" in (c / "analysis/summary.md").read_text() or " failed: " in (c / "analysis/summary.md").read_text():
            print("TEST FAILURE")
            sys.exit(1)
        md = (c / "analysis/summary.md").read_text()
        for t in ("B1 — Conformance", "B1 — Packet level", "B2 — Every operating point", "B2 — Inter-arrival",
                  "B3 — Industrial", "ON/OFF", "B5 — Synchronized", "B7 — Best effort", "B6 — Stock",
                  "B6 — Industrial", "B4 — Per-core", "B7b — Best effort"):
            if t not in md:
                print("TEST FAILURE: missing section", t)
                sys.exit(1)
        figs = sorted(x.name for x in (c / "analysis/figures").glob("*.png"))
        print("figures:", figs)
        print(md[:400])
        print("ALL ANALYSIS TESTS PASSED")


if __name__ == "__main__":
    main()
