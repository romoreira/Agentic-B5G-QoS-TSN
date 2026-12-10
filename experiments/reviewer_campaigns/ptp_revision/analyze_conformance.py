#!/usr/bin/env python3
"""Derive reproducible CSV tables from raw PTP receiver captures; no plots."""

import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path
import re
import statistics
import struct

from scapy.all import IP, UDP, PcapNgReader, PcapReader


def write_csv(path, rows, fields):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def in_window(phase, window):
    return window[0] <= phase < window[1]


def distance_to_boundary(phase, window, cycle):
    return min(min((phase - edge) % cycle, (edge - phase) % cycle)
               for edge in window)


def counter(obj, key):
    return int(obj.get(key, 0) or 0)


def cls(status, qfi):
    return next((c for c in status.get("classes", []) if int(c.get("qfi", -1)) == qfi), {})


def gate_packets(path, downstream):
    if not path.exists():
        return None
    pattern = r"^\s*\d+:\s+batches\s+\d+\s+packets\s+(\d+)\s+->\s+\d+:" + re.escape(downstream) + r"\b"
    matches = re.findall(pattern, path.read_text(), re.MULTILINE)
    return sum(map(int, matches)) if matches else None


def parse_capture(tx_path, rx_path):
    tx = {q: [] for q in (1, 2, 3)}
    rx = {q: [] for q in (1, 2, 3)}
    teids = {1: 1, 11: 2, 21: 3}
    with PcapNgReader(str(tx_path)) as packets:
        for pkt in packets:
            if IP not in pkt or UDP not in pkt:
                continue
            stamp_ns = int(Decimal(str(pkt.time)) * 1_000_000_000)
            if pkt[UDP].dport == 2152:
                raw = bytes(pkt[UDP].payload)
                if len(raw) >= 8:
                    qfi = teids.get(struct.unpack("!I", raw[4:8])[0])
                    if qfi:
                        tx[qfi].append(stamp_ns)
    with PcapReader(str(rx_path)) as packets:
        for pkt in packets:
            if IP not in pkt or UDP not in pkt or pkt[UDP].dport != 9000:
                continue
            stamp_ns = int(Decimal(str(pkt.time)) * 1_000_000_000)
            if pkt[IP].dst == "10.20.20.2":
                for qfi in rx:
                    if pkt[IP].src == f"17.0.{qfi}.1":
                        rx[qfi].append(stamp_ns)
                        break
    return tx, rx


def analyze(root, guard_ns, step_ns):
    runs, phases, theta_rows = [], [], []
    for run_dir in sorted(root.glob("rep*_*")):
        if not (run_dir / "DONE").is_file():
            continue
        cfg = json.loads((run_dir / "config.json").read_text())
        before = json.loads((run_dir / "tas_before.json").read_text())
        after = json.loads((run_dir / "tas_after.json").read_text())
        cycle = int(cfg["cycle_ns"])
        theta = int(cfg["theta_ns"])
        tx, rx = parse_capture(run_dir / "tx.pcapng", run_dir / "rx_hw.pcap")
        for qfi in (1, 2, 3):
            window = [int(x) for x in cfg["windows_ns"][str(qfi)]]
            tx_count, rx_count = len(tx[qfi]), len(rx[qfi])
            expected = int(cfg["packets_per_class"])
            if tx_count != expected or rx_count > tx_count:
                raise ValueError(f"{run_dir.name}/QFI{qfi}: captured TX={tx_count}, "
                                 f"RX={rx_count}; expected TX={expected}. "
                                 "Capture overflow or unrelated traffic; refusing to compute C")
            tx_bins = len({(ts % cycle) // (cycle // 10) for ts in tx[qfi]})
            if int(cfg.get("phase_streams_per_class", 1)) > 1 and tx_bins < 8:
                raise ValueError(f"{run_dir.name}/QFI{qfi}: TX covers only {tx_bins}/10 "
                                 "phase bins; the intended phase sweep did not occur")
            values = [((ts + theta) % cycle) for ts in rx[qfi]]
            rx_bins = len({value // (cycle // 10) for value in values})
            inside = sum(in_window(value, window) for value in values)
            uncertain = sum(distance_to_boundary(value, window, cycle) <= guard_ns
                            for value in values)
            definite_inside = sum(in_window(value, window) and
                                  distance_to_boundary(value, window, cycle) > guard_ns
                                  for value in values)
            arrivals = sorted(rx[qfi])
            intervals = [(b - a) / 1000 for a, b in zip(arrivals, arrivals[1:])]
            old, new = cls(before, qfi), cls(after, qfi)
            released = counter(new, "released") - counter(old, "released")
            hold_sum = counter(new, "hold_ns_sum") - counter(old, "hold_ns_sum")
            if released < 0 or hold_sum < 0:
                raise ValueError(f"TAS counters reset during {run_dir.name}")
            policer_before = gate_packets(run_dir / "module_sliceMeter_before.txt", "sliceMeterRed")
            policer_after = gate_packets(run_dir / "module_sliceMeter_after.txt", "sliceMeterRed")
            policer_delta = (policer_after - policer_before if
                             policer_before is not None and policer_after is not None else "")
            if isinstance(policer_delta, int) and policer_delta < 0:
                raise ValueError(f"sliceMeter counters reset during {run_dir.name}")
            runs.append({
                "run_id": cfg["run_id"], "mode": cfg["mode"],
                "repetition": cfg["repetition"], "qfi": qfi,
                "tx": tx_count, "rx": rx_count, "lost": tx_count - rx_count,
                "tx_phase_bins_100us": tx_bins,
                "rx_phase_bins_100us": rx_bins,
                "c_received": inside / rx_count if rx_count else "",
                "c_all_sent": inside / tx_count if tx_count else "",
                "c_definite_lower": definite_inside / tx_count if tx_count else "",
                "c_possible_upper": (definite_inside + uncertain) / tx_count if tx_count else "",
                "uncertain_boundary": uncertain,
                "window_fraction": (window[1] - window[0]) / cycle,
                "interarrival_mean_us": statistics.mean(intervals) if intervals else "",
                "interarrival_sd_us": statistics.stdev(intervals) if len(intervals) > 1 else "",
                "tas_released_delta": released,
                "tas_hold_mean_us": hold_sum / released / 1000 if released else "",
                "tas_late_drop_delta": counter(new, "dropped_late") - counter(old, "dropped_late"),
                "tas_full_drop_delta": counter(new, "dropped_full") - counter(old, "dropped_full"),
                "policer_red_total_run": policer_delta,
            })
            for i, (ts, value) in enumerate(zip(rx[qfi], values)):
                phases.append({"run_id": cfg["run_id"], "qfi": qfi,
                               "rx_index": i, "rx_epoch_ns": ts,
                               "phase_ns": value, "in_window": int(in_window(value, window)),
                               "boundary_uncertain": int(distance_to_boundary(value, window, cycle) <= guard_ns)})
            for delta in range(-cycle // 2, cycle // 2 + 1, step_ns):
                matched = sum(in_window((ts + theta + delta) % cycle, window) for ts in rx[qfi])
                theta_rows.append({"run_id": cfg["run_id"], "qfi": qfi,
                                   "theta_delta_ns": delta, "conformance_all_sent": matched / tx_count})
    if not runs:
        raise ValueError(f"No completed runs under {root}")
    write_csv(root / "runs.csv", runs, list(runs[0]))
    write_csv(root / "phase_samples.csv", phases,
              ["run_id", "qfi", "rx_index", "rx_epoch_ns", "phase_ns", "in_window", "boundary_uncertain"])
    write_csv(root / "theta_sensitivity.csv", theta_rows,
              ["run_id", "qfi", "theta_delta_ns", "conformance_all_sent"])
    print(f"{len(runs)} class/run records; wrote runs.csv, phase_samples.csv, theta_sensitivity.csv")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("campaign", type=Path)
    p.add_argument("--boundary-guard-us", type=int, default=20)
    p.add_argument("--theta-step-us", type=int, default=10)
    args = p.parse_args()
    if args.boundary_guard_us < 0 or args.theta_step_us <= 0:
        p.error("guard must be nonnegative; step must be positive")
    analyze(args.campaign, args.boundary_guard_us * 1000, args.theta_step_us * 1000)


if __name__ == "__main__":
    main()
