#!/usr/bin/env python3
"""Join TRex TX, TasQueue trace and UE hardware RX by probe ID, and validate.

Inputs (one run):
  --tx     TRex endpoint capture (pcapng), CLOCK_REALTIME on node-ue
  --trace  TasQueue trace dump (.bin), CLOCK_REALTIME on node-upf
  --rx     tcpdump -j adapter_unsynced capture on RETURN (pcap), RETURN PHC
  --meta   metadata JSON written by fabric/capture_probes.py
  --snapshot  optional <prefix>.snapshot.json from upf/tas-trace.sh dump
              (provides class windows for in-window flags)

Outputs in --out:
  packets.csv      one row per probe ID seen anywhere
  validation.json  counts, set differences and PASS/FAIL checks

Time quantities are named for what they are:
  hold_ns          r_ns - q_ns   (TasQueue enqueue -> dequeue decision)
  release_to_rx_ns rx_ns - r_ns  (dequeue decision -> UE RX timestamp; it
                   includes the BESS downstream path, N6 NIC TX, the link and
                   the receiving NIC. It is NOT a gate-to-wire measurement.)
The three timestamps come from three clocks (UPF realtime, UE realtime,
RETURN PHC). Cross-clock differences carry their synchronisation error.

Exit status 0 only if every check passes.
"""

import argparse
import csv
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe_trace_lib as lib  # noqa: E402


def load_capture(path, run_tag, want_encapsulated):
    """Return ({probe_id: ts_ns}, stats)."""
    first = {}
    dup = Counter()
    other_tag = 0
    non_probe = 0
    wrong_form = 0
    for ts, frame in lib.read_packets(path):
        p = lib.parse_probe(frame)
        if p is None:
            non_probe += 1
            continue
        if p.run_tag != run_tag:
            other_tag += 1
            continue
        if p.encapsulated != want_encapsulated:
            wrong_form += 1
            continue
        if p.probe_id in first:
            dup[p.probe_id] += 1
            continue
        first[p.probe_id] = ts
    return first, {
        "probes": len(first),
        "duplicate_ids": len(dup),
        "duplicate_frames": sum(dup.values()),
        "other_run_tag": other_tag,
        "non_probe_frames": non_probe,
        "unexpected_encapsulation": wrong_form,
    }


def load_windows(snapshot_path):
    if snapshot_path is None:
        return {}
    snap = json.loads(Path(snapshot_path).read_text())
    sched = snap.get("get_schedule", {})
    windows = {}
    for c in sched.get("classes", []):
        if c.get("best_effort"):
            continue
        windows[int(c.get("qfi", 0))] = (int(c.get("window_start_ns", 0)),
                                         int(c.get("window_end_ns", 0)))
    return windows


def summary(values):
    if not values:
        return None
    values = sorted(values)
    n = len(values)
    return {
        "n": n,
        "min": values[0],
        "p50": values[n // 2],
        "p99": values[min(n - 1, (99 * n) // 100)],
        "max": values[-1],
        "mean": statistics.fmean(values),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tx", type=Path, required=True)
    ap.add_argument("--trace", type=Path, required=True)
    ap.add_argument("--rx", type=Path, required=True)
    ap.add_argument("--meta", type=Path, required=True)
    ap.add_argument("--snapshot", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rx-offset-ns", type=int, default=0,
                    help="Added to RX timestamps (e.g. -37000000000 if the "
                         "RETURN PHC runs on TAI). Default 0; recorded.")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    meta = json.loads(args.meta.read_text())
    run_tag = int(meta["run_tag"])
    shift = int(meta.get("id_session_shift", 28))
    total = int(meta["total_per_session"])
    expected = set()
    if meta.get("streams"):
        for st in meta["streams"]:
            base = int(st["probe_id_base"])
            expected.update(range(base, base + int(st["count"])))
    else:
        for s in meta["sessions"].values():
            base = int(s["probe_id_base"])
            expected.update(range(base, base + total))

    tx, tx_stats = load_capture(args.tx, run_tag, want_encapsulated=True)
    rx, rx_stats = load_capture(args.rx, run_tag, want_encapsulated=False)
    if args.rx_offset_ns:
        rx = {k: v + args.rx_offset_ns for k, v in rx.items()}

    header, records = lib.read_trace(args.trace)
    trace = {}
    trace_dup = Counter()
    trace_other_tag = 0
    trace_untagged = 0
    for rec in records:
        if not rec["flags"] & lib.FLAG_PROBE_VALID:
            trace_untagged += 1
            continue
        if rec["run_tag"] != run_tag:
            trace_other_tag += 1
            continue
        if rec["probe_id"] in trace:
            trace_dup[rec["probe_id"]] += 1
            continue
        trace[rec["probe_id"]] = rec
    events = Counter(lib.EVENT_NAMES.get(r["event"], str(r["event"]))
                     for r in trace.values())
    forwarded = {k for k, r in trace.items() if r["event"] in lib.FORWARDED_EVENTS}
    dropped = set(trace) - forwarded

    H = header["hyperperiod_ns"] or 1_000_000
    offset = header["phase_offset_ns"]
    windows = load_windows(args.snapshot)

    rows = []
    holds, rel_rx, tx_q = [], [], []
    for pid in sorted(set(tx) | set(trace) | set(rx)):
        rec = trace.get(pid)
        qfi = pid >> shift
        row = {
            "probe_id": pid,
            "session": qfi,
            "class_value": rec["class_value"] if rec else "",
            "event": lib.EVENT_NAMES.get(rec["event"], rec["event"]) if rec else "",
            "tx_ns": tx.get(pid, ""),
            "q_ns": rec["q_ns"] if rec and rec["flags"] & lib.FLAG_Q_VALID else "",
            "r_ns": rec["r_ns"] if rec and rec["r_ns"] else "",
            "rx_ns": rx.get(pid, ""),
            "q_phase_ns": rec["q_phase_ns"] if rec else "",
            "r_phase_ns": rec["r_phase_ns"] if rec and rec["r_ns"] else "",
            "rx_phase_ns": lib.phase_ns(rx[pid], H, offset) if pid in rx else "",
            "wire_len": rec["wire_len"] if rec else "",
            "burst_pos": rec["burst_pos"] if rec else "",
            "mode": rec["mode"] if rec else "",
            "schedule_generation": rec["schedule_generation"] if rec else "",
        }
        q, r, t, x = row["q_ns"], row["r_ns"], row["tx_ns"], row["rx_ns"]
        row["tx_to_q_ns"] = q - t if q != "" and t != "" else ""
        row["hold_ns"] = r - q if r != "" and q != "" else ""
        row["release_to_rx_ns"] = x - r if x != "" and r != "" else ""
        row["tx_to_rx_ns"] = x - t if x != "" and t != "" else ""
        win = windows.get(rec["class_value"]) if rec else None
        if win:
            row["r_in_window"] = int(win[0] <= row["r_phase_ns"] < win[1]) \
                if row["r_phase_ns"] != "" else ""
            row["rx_in_window"] = int(win[0] <= row["rx_phase_ns"] < win[1]) \
                if row["rx_phase_ns"] != "" else ""
        else:
            row["r_in_window"] = row["rx_in_window"] = ""
        for key, bucket in (("hold_ns", holds), ("release_to_rx_ns", rel_rx),
                            ("tx_to_q_ns", tx_q)):
            if row[key] != "":
                bucket.append(row[key])
        rows.append(row)

    fields = list(rows[0].keys()) if rows else ["probe_id"]
    with open(args.out / "packets.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    def ids(s, limit=20):
        return sorted(s)[:limit]

    tx_ids, trace_ids, rx_ids = set(tx), set(trace), set(rx)
    rel_rx_summary = summary(rel_rx)
    checks = {
        "tx_equals_expected": tx_ids == expected,
        "no_duplicates": not (tx_stats["duplicate_ids"] or rx_stats["duplicate_ids"]
                              or trace_dup),
        "trace_no_overflow": header["overflow"] == 0,
        "trace_no_unwritten": header["unwritten"] == 0,
        "trace_no_foreign_run_tag": trace_other_tag == 0,
        "every_tx_has_one_terminal_record": tx_ids == trace_ids,
        "rx_equals_forwarded": rx_ids == forwarded,
        "no_dropped_probe_at_rx": not (dropped & rx_ids),
        # Sanity, not a correction: a negative or > 1 s median means the RX
        # clock is in another domain (e.g. TAI) or the clocks are not synced.
        "release_to_rx_plausible": bool(
            rel_rx_summary and 0 <= rel_rx_summary["p50"] < 1_000_000_000),
    }
    report = {
        "run_tag": f"0x{run_tag:08x}",
        "inputs": {k: str(getattr(args, k)) for k in
                   ("tx", "trace", "rx", "meta", "snapshot")},
        "rx_offset_ns": args.rx_offset_ns,
        "expected_probes": len(expected),
        "tx": tx_stats,
        "rx": rx_stats,
        "trace_header": header,
        "trace": {
            "records": len(records),
            "probes": len(trace),
            "untagged_records": trace_untagged,
            "foreign_run_tag": trace_other_tag,
            "duplicate_ids": len(trace_dup),
            "events": dict(events),
        },
        "sets": {
            "expected_not_tx": ids(expected - tx_ids),
            "tx_not_trace": ids(tx_ids - trace_ids),
            "trace_not_tx": ids(trace_ids - tx_ids),
            "forwarded_not_rx": ids(forwarded - rx_ids),
            "rx_not_forwarded": ids(rx_ids - forwarded),
            "counts": {
                "expected_not_tx": len(expected - tx_ids),
                "tx_not_trace": len(tx_ids - trace_ids),
                "trace_not_tx": len(trace_ids - tx_ids),
                "forwarded_not_rx": len(forwarded - rx_ids),
                "rx_not_forwarded": len(rx_ids - forwarded),
            },
        },
        "timing_ns": {
            "tx_to_q": summary(tx_q),
            "hold": summary(holds),
            "release_to_rx": rel_rx_summary,
        },
        "checks": checks,
        "pass": all(checks.values()),
    }
    (args.out / "validation.json").write_text(json.dumps(report, indent=2) + "\n")

    print(f"run_tag={report['run_tag']} expected={len(expected)} tx={len(tx)} "
          f"trace={len(trace)} forwarded={len(forwarded)} rx={len(rx)} "
          f"events={dict(events)}")
    for name, ok in checks.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("RESULT:", "PASS" if report["pass"] else "FAIL")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
