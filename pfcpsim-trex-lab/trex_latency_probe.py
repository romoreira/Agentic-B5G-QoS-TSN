#!/usr/bin/env python3

import argparse
import csv
import math
import statistics
import struct
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from trex_stl_lib.api import (
    STLClient,
    STLStream,
    STLPktBuilder,
    STLTXSingleBurst,
    STLScVmRaw,
    STLVmFlowVar,
    STLVmWrFlowVar,
    STLFlowLatencyStats,
)
from scapy.all import Ether, IP, UDP, Raw


# ============================================================
# TAS-UPF topology
# ============================================================

def _topology_macs():
    """N3 MACs of the current FABRIC slice: env vars, else fabric-topology.env."""
    import os
    env = {}
    for path in (os.environ.get("FABRIC_TOPOLOGY_CONFIG"),
                 os.path.expanduser("~/fabric-topology.env"),
                 os.path.expanduser("~/Agentic-B5G-QoS-TSN/fabric-topology.env")):
        if path and os.path.isfile(path):
            for line in open(path):
                key, sep, val = line.strip().partition("=")
                if sep and not key.startswith("#"):
                    env[key] = val.strip().strip("'\"")
            break
    env.update({k: os.environ[k] for k in ("UE_N3_MAC", "UPF_N3_MAC") if k in os.environ})
    if "UE_N3_MAC" not in env or "UPF_N3_MAC" not in env:
        raise SystemExit("UE_N3_MAC/UPF_N3_MAC not found: set FABRIC_TOPOLOGY_CONFIG")
    return env["UE_N3_MAC"], env["UPF_N3_MAC"]


UE_N3_MAC, UPF_N3_MAC = _topology_macs()

UE_N3_IP = "10.10.10.2"
UPF_N3_IP = "10.10.10.1"

INNER_DST = "10.20.20.2"
INNER_DPORT = 9000

SESSIONS = {
    1: {
        "base_id": 1,
        "ul_teid": 1,
        "qfi": 1,
        "inner_src": "17.0.1.1",
        "sport": 12001,
    },
    2: {
        "base_id": 11,
        "ul_teid": 11,
        "qfi": 2,
        "inner_src": "17.0.2.1",
        "sport": 12002,
    },
    3: {
        "base_id": 21,
        "ul_teid": 21,
        "qfi": 3,
        "inner_src": "17.0.3.1",
        "sport": 12003,
    },
}


# Payload carried inside the inner UDP packet.
#
# 4 bytes magic   TLAT
# 1 byte  slice
# 1 byte  QFI
# 2 bytes reserved
# 4 bytes sequence number
#
# The sequence number is modified by the TRex VM for every packet.
MAGIC = b"TLAT"
PROBE_FMT = "!4sBBHI"
PROBE_LEN = struct.calcsize(PROBE_FMT)
SEQ_OFFSET_IN_PROBE = 8


def percentile(values, pct):
    if not values:
        return None

    data = sorted(values)

    if len(data) == 1:
        return data[0]

    pos = (len(data) - 1) * pct / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)

    if lo == hi:
        return data[lo]

    frac = pos - lo
    return data[lo] * (1.0 - frac) + data[hi] * frac


def fmt(value):
    if value is None:
        return "-"
    return f"{value:.3f}"


def build_probe_stream(sid, pps, total):
    cfg = SESSIONS[sid]

    probe = struct.pack(
        PROBE_FMT,
        MAGIC,
        sid,
        cfg["qfi"],
        0,
        0,
    )

    # Additional payload space for the TRex latency instrumentation.
    probe += b"\x00" * 32

    # UDP checksums are deliberately disabled for IPv4.
    # The sequence number will be modified in-place by the TRex VM.
    inner = (
        IP(
            src=cfg["inner_src"],
            dst=INNER_DST,
            id=0xFFFF,
            tos=0x01,
        )
        / UDP(
            sport=cfg["sport"],
            dport=INNER_DPORT,
            chksum=0,
        )
        / Raw(probe)
    )

    inner_bytes = bytes(inner)

    # GTPv1-U G-PDU
    gtpu = struct.pack(
        "!BBHI",
        0x30,
        0xFF,
        len(inner_bytes),
        cfg["ul_teid"],
    )

    pkt = (
        Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
        / IP(src=UE_N3_IP, dst=UPF_N3_IP)
        / UDP(
            sport=2152,
            dport=2152,
            chksum=0,
        )
        / Raw(gtpu + inner_bytes)
    )

    raw_pkt = bytes(pkt)

    marker_offset = raw_pkt.find(MAGIC)
    if marker_offset < 0:
        raise RuntimeError("TLAT marker not found in generated packet")

    seq_offset = marker_offset + SEQ_OFFSET_IN_PROBE

    seq_name = f"lat_seq_{sid}"

    vm = STLScVmRaw(
        [
            STLVmFlowVar(
                name=seq_name,
                min_value=0,
                max_value=total - 1,
                size=4,
                step=1,
                op="inc",
            ),
            STLVmWrFlowVar(
                fv_name=seq_name,
                pkt_offset=seq_offset,
                is_big=True,
            ),
        ]
    )

    return STLStream(
        name=f"latency_slice{sid}_qfi{cfg['qfi']}",
        packet=STLPktBuilder(pkt=pkt, vm=vm),
        flow_stats=STLFlowLatencyStats(pg_id=sid),
        mode=STLTXSingleBurst(
            total_pkts=total,
            pps=pps,
        ),
    )


def decode_probe(binary):
    data = bytes(binary)

    offset = data.find(MAGIC)
    if offset < 0:
        return None

    if len(data) < offset + PROBE_LEN:
        return None

    magic, sid, qfi, reserved, seq = struct.unpack_from(
        PROBE_FMT, data, offset
    )

    if magic != MAGIC:
        return None

    if sid not in SESSIONS:
        return None

    return {
        "sid": sid,
        "qfi": qfi,
        "seq": seq,
    }


def packet_src_ip(binary):
    try:
        pkt = Ether(bytes(binary))
        if IP in pkt:
            return pkt[IP].src
    except Exception:
        pass
    return ""


def capture_role(binary):
    try:
        pkt = Ether(bytes(binary))

        if IP not in pkt or UDP not in pkt:
            return None

        dport = int(pkt[UDP].dport)

        if dport == 2152:
            return "tx"

        if dport == INNER_DPORT:
            return "rx"

    except Exception:
        pass

    return None


def parse_capture(pkts, is_rx):
    events = []
    malformed = 0

    for pkt in pkts:
        probe = decode_probe(pkt["binary"])

        if probe is None:
            malformed += 1
            continue

        event = {
            **probe,
            "ts": float(pkt["ts"]),
            "src_ip": packet_src_ip(pkt["binary"]) if is_rx else "",
        }

        events.append(event)

    return events, malformed


def rfc3550_jitter(latencies):
    """
    RFC 3550-style smoothed inter-packet delay variation.

    Here each latency value is a measured transit time in microseconds.
    """
    if len(latencies) < 2:
        return 0.0

    jitter = 0.0
    previous = latencies[0]

    for current in latencies[1:]:
        delta = abs(current - previous)
        jitter += (delta - jitter) / 16.0
        previous = current

    return jitter


def analyze_slice(sid, tx_events, rx_events, expected_total):
    cfg = SESSIONS[sid]

    tx_events = sorted(tx_events, key=lambda x: x["ts"])
    rx_events = sorted(rx_events, key=lambda x: x["ts"])

    tx_map = {}
    rx_map = {}

    for event in tx_events:
        tx_map.setdefault(event["seq"], event)

    for event in rx_events:
        rx_map.setdefault(event["seq"], event)

    tx_duplicates = len(tx_events) - len(tx_map)
    rx_duplicates = len(rx_events) - len(rx_map)

    tx_seq = set(tx_map)
    rx_seq = set(rx_map)

    matched_seq = tx_seq & rx_seq
    missing_seq = tx_seq - rx_seq
    unexpected_seq = rx_seq - tx_seq

    # Actual transmission order from TRex timestamps.
    tx_order = [
        event["seq"]
        for event in tx_events
        if tx_map[event["seq"]] is event
    ]

    latency_by_seq = {}

    for seq in matched_seq:
        latency_us = (
            rx_map[seq]["ts"] - tx_map[seq]["ts"]
        ) * 1_000_000.0

        latency_by_seq[seq] = latency_us

    # Delay variation follows actual TX order, rather than assuming
    # numerical sequence order across TRex worker cores.
    ordered_latencies = [
        latency_by_seq[seq]
        for seq in tx_order
        if seq in latency_by_seq
    ]

    abs_ipdv = [
        abs(ordered_latencies[i] - ordered_latencies[i - 1])
        for i in range(1, len(ordered_latencies))
    ]

    # Reordering is measured relative to actual TX ordering.
    tx_rank = {
        seq: rank
        for rank, seq in enumerate(tx_order)
    }

    seen_rx = set()
    rx_ranks = []

    for event in rx_events:
        seq = event["seq"]

        if seq in seen_rx or seq not in tx_rank:
            continue

        seen_rx.add(seq)
        rx_ranks.append(tx_rank[seq])

    reordered = 0
    highest_rank = -1

    for rank in rx_ranks:
        if rank < highest_rank:
            reordered += 1
        else:
            highest_rank = rank

    # Receiver inter-arrival characteristics.
    unique_rx = []
    seen = set()

    for event in rx_events:
        if event["seq"] in seen:
            continue
        seen.add(event["seq"])
        unique_rx.append(event)

    rx_iat_us = [
        (unique_rx[i]["ts"] - unique_rx[i - 1]["ts"]) * 1_000_000.0
        for i in range(1, len(unique_rx))
    ]

    rx_iat_mean = (
        statistics.mean(rx_iat_us)
        if rx_iat_us else None
    )

    rx_iat_std = (
        statistics.pstdev(rx_iat_us)
        if len(rx_iat_us) >= 2
        else 0.0 if rx_iat_us else None
    )

    rx_iat_cv = (
        rx_iat_std / rx_iat_mean
        if rx_iat_mean and rx_iat_mean > 0
        else None
    )

    src_mismatch = sum(
        1
        for event in unique_rx
        if event["src_ip"] != cfg["inner_src"]
    )

    latencies = list(latency_by_seq.values())

    sent = len(tx_map)
    received = len(rx_map)
    lost = len(missing_seq)

    loss_pct = (
        100.0 * lost / sent
        if sent else 0.0
    )

    negative_latency = sum(
        1 for value in latencies
        if value < 0
    )

    result = {
        "slice": f"slice{sid}",
        "qfi": cfg["qfi"],
        "expected": expected_total,
        "sent_unique": sent,
        "received_unique": received,
        "matched": len(matched_seq),
        "lost": lost,
        "loss_pct": loss_pct,
        "tx_duplicates": tx_duplicates,
        "rx_duplicates": rx_duplicates,
        "unexpected_rx": len(unexpected_seq),
        "reordered": reordered,
        "src_ip_mismatch": src_mismatch,
        "negative_latency": negative_latency,

        "latency_mean_us":
            statistics.mean(latencies)
            if latencies else None,

        "latency_std_us":
            statistics.pstdev(latencies)
            if len(latencies) >= 2
            else 0.0 if latencies else None,

        "latency_min_us":
            min(latencies)
            if latencies else None,

        "latency_p50_us":
            percentile(latencies, 50),

        "latency_p95_us":
            percentile(latencies, 95),

        "latency_p99_us":
            percentile(latencies, 99),

        "latency_max_us":
            max(latencies)
            if latencies else None,

        "ipdv_abs_mean_us":
            statistics.mean(abs_ipdv)
            if abs_ipdv else None,

        "ipdv_abs_p95_us":
            percentile(abs_ipdv, 95),

        "jitter_rfc3550_us":
            rfc3550_jitter(ordered_latencies),

        "rx_iat_mean_us":
            rx_iat_mean,

        "rx_iat_std_us":
            rx_iat_std,

        "rx_iat_cv":
            rx_iat_cv,
    }

    packet_rows = []

    for seq in tx_order:
        tx = tx_map[seq]
        rx = rx_map.get(seq)

        packet_rows.append(
            {
                "slice": f"slice{sid}",
                "qfi": cfg["qfi"],
                "seq": seq,
                "tx_ts_s": f"{tx['ts']:.9f}",
                "rx_ts_s":
                    f"{rx['ts']:.9f}"
                    if rx else "",
                "latency_us":
                    f"{latency_by_seq[seq]:.6f}"
                    if seq in latency_by_seq else "",
                "rx_src_ip":
                    rx["src_ip"]
                    if rx else "",
                "matched":
                    1 if rx else 0,
            }
        )

    return result, packet_rows


def main():
    parser = argparse.ArgumentParser(
        description="TAS-UPF per-slice E2E latency probe"
    )

    parser.add_argument(
        "--server",
        default="localhost",
    )

    parser.add_argument(
        "--tx-port",
        type=int,
        default=0,
    )

    parser.add_argument(
        "--rx-port",
        type=int,
        default=1,
    )

    parser.add_argument(
        "--session",
        choices=["1", "2", "3", "all"],
        default="1",
    )

    parser.add_argument(
        "--pps",
        type=float,
        default=100.0,
        help="Probe packets/s per selected slice",
    )

    parser.add_argument(
        "--total",
        type=int,
        default=1000,
        help="Probe packets per selected slice",
    )

    parser.add_argument(
        "--drain-ms",
        type=float,
        default=500.0,
        help="Wait after TX completion before stopping RX capture",
    )

    parser.add_argument(
        "--out-root",
        default=(
            "/home/ubuntu/Agentic-B5G-QoS-TSN/"
            "results/latency"
        ),
    )

    args = parser.parse_args()

    if args.total <= 0:
        raise SystemExit("--total must be > 0")

    if args.pps <= 0:
        raise SystemExit("--pps must be > 0")

    if args.session == "all":
        selected = [1, 2, 3]
    else:
        selected = [int(args.session)]

    expected_packets = len(selected) * args.total

    run_name = datetime.now().strftime(
        "run_%Y%m%d_%H%M%S"
    )

    out_dir = Path(args.out_root) / run_name
    out_dir.mkdir(parents=True, exist_ok=False)

    print(f"Output: {out_dir}")
    print(
        "Selected:",
        ", ".join(
            f"slice{sid}/QFI{SESSIONS[sid]['qfi']}"
            for sid in selected
        ),
    )
    print(
        f"Probe load: {args.pps} pps/slice, "
        f"{args.total} packets/slice"
    )

    client = STLClient(
        server=args.server,
        verbose_level="error",
    )

    combined_capture = None

    try:
        client.connect()

        ports = [args.tx_port, args.rx_port]

        # Clean ownership, streams, counters and previous captures.
        client.reset(ports=ports)

        # TRex capture requires service mode.
        client.set_service_mode(ports=ports)

        # IMPORTANT:
        # TX and RX are captured by the SAME TRex capture object.
        # This keeps both timestamps in the same capture time domain.
        combined_capture = client.start_capture(
            tx_ports=[args.tx_port],
            rx_ports=[args.rx_port],
            limit=expected_packets * 2,
            mode="fixed",
            bpf_filter=(
                f"udp and "
                f"(dst port 2152 or dst port {INNER_DPORT})"
            ),
        )

        streams = [
            build_probe_stream(
                sid,
                args.pps,
                args.total,
            )
            for sid in selected
        ]

        client.add_streams(
            ports=args.tx_port,
            streams=streams,
        )

        client.clear_stats(ports=ports)
        client.clear_pgid_stats()

        print("Starting probe traffic...")

        client.start(
            ports=args.tx_port,
            force=True,
        )

        client.wait_on_traffic(
            ports=args.tx_port,
        )

        time.sleep(
            args.drain_ms / 1000.0
        )

        # Native TRex latency/jitter statistics.
        pg_stats = client.get_pgid_stats(selected)

        print()
        print("===== TRex native latency =====")

        for sid in selected:
            lat_obj = pg_stats.get("latency", {}).get(sid)

            if not lat_obj:
                print(
                    f"slice{sid}/QFI{SESSIONS[sid]['qfi']}: "
                    "NO LATENCY STATS"
                )
                continue

            lat = lat_obj.get("latency", {})
            err = lat_obj.get("err_cntrs", {})

            print(
                f"slice{sid}/QFI{SESSIONS[sid]['qfi']}: "
                f"avg={lat.get('average')} us "
                f"min={lat.get('total_min')} us "
                f"max={lat.get('total_max')} us "
                f"jitter={lat.get('jitter')} us "
                f"dropped={err.get('dropped')} "
                f"ooo={err.get('out_of_order')} "
                f"dup={err.get('dup')}"
            )

        captured_packets = []

        client.stop_capture(
            combined_capture["id"],
            output=captured_packets,
        )
        combined_capture = None

        tx_packets = []
        rx_packets = []
        unknown_packets = []

        for pkt in captured_packets:
            role = capture_role(pkt["binary"])

            if role == "tx":
                tx_packets.append(pkt)
            elif role == "rx":
                rx_packets.append(pkt)
            else:
                unknown_packets.append(pkt)

        print(
            f"Raw capture: TX={len(tx_packets)}, "
            f"RX={len(rx_packets)}, "
            f"unknown={len(unknown_packets)}"
        )

        tx_events, tx_malformed = parse_capture(
            tx_packets,
            is_rx=False,
        )

        rx_events, rx_malformed = parse_capture(
            rx_packets,
            is_rx=True,
        )

        print(
            f"Decoded probes: TX={len(tx_events)}, "
            f"RX={len(rx_events)}"
        )

        print(
            f"Malformed/non-probe: "
            f"TX={tx_malformed}, RX={rx_malformed}"
        )

        tx_by_sid = defaultdict(list)
        rx_by_sid = defaultdict(list)

        for event in tx_events:
            tx_by_sid[event["sid"]].append(event)

        for event in rx_events:
            rx_by_sid[event["sid"]].append(event)

        summaries = []
        packet_rows = []

        for sid in selected:
            summary, rows = analyze_slice(
                sid,
                tx_by_sid[sid],
                rx_by_sid[sid],
                args.total,
            )

            summaries.append(summary)
            packet_rows.extend(rows)

        summary_file = out_dir / "summary.csv"
        packets_file = out_dir / "packets.csv"

        with summary_file.open(
            "w",
            newline="",
        ) as f:
            writer = csv.DictWriter(
                f,
                fieldnames=list(summaries[0].keys()),
            )
            writer.writeheader()
            writer.writerows(summaries)

        with packets_file.open(
            "w",
            newline="",
        ) as f:
            fields = [
                "slice",
                "qfi",
                "seq",
                "tx_ts_s",
                "rx_ts_s",
                "latency_us",
                "rx_src_ip",
                "matched",
            ]

            writer = csv.DictWriter(
                f,
                fieldnames=fields,
            )
            writer.writeheader()
            writer.writerows(packet_rows)

        print()
        print(
            "slice  qfi  sent  recv  lost  "
            "mean_us  p95_us  p99_us  "
            "jitter_us  reorder"
        )

        for row in summaries:
            print(
                f"{row['slice']:<6} "
                f"{row['qfi']:>3} "
                f"{row['sent_unique']:>5} "
                f"{row['received_unique']:>5} "
                f"{row['lost']:>5} "
                f"{fmt(row['latency_mean_us']):>8} "
                f"{fmt(row['latency_p95_us']):>8} "
                f"{fmt(row['latency_p99_us']):>8} "
                f"{fmt(row['jitter_rfc3550_us']):>9} "
                f"{row['reordered']:>7}"
            )

        print()
        print(f"Summary : {summary_file}")
        print(f"Packets : {packets_file}")

        # Fail loudly if the measurement itself is invalid.
        bad = False

        for row in summaries:
            if row["sent_unique"] != args.total:
                print(
                    f"[ERROR] {row['slice']}: "
                    "TX sequence coverage is not exact"
                )
                bad = True

            if row["tx_duplicates"] != 0:
                print(
                    f"[ERROR] {row['slice']}: "
                    f"{row['tx_duplicates']} TX duplicates"
                )
                bad = True

            if row["src_ip_mismatch"] != 0:
                print(
                    f"[ERROR] {row['slice']}: "
                    f"{row['src_ip_mismatch']} RX source-IP mismatches"
                )
                bad = True

            if row["negative_latency"] != 0:
                print(
                    f"[ERROR] {row['slice']}: "
                    "negative measured latency"
                )
                bad = True

        if bad:
            raise SystemExit(2)

    finally:
        try:
            if combined_capture is not None:
                client.stop_capture(
                    combined_capture["id"],
                    output=[],
                )
        except Exception:
            pass

        try:
            client.remove_all_captures()
        except Exception:
            pass

        try:
            client.remove_all_streams(
                ports=[args.tx_port]
            )
        except Exception:
            pass

        try:
            client.set_service_mode(
                ports=[args.tx_port, args.rx_port],
                enabled=False,
            )
        except Exception:
            pass

        try:
            client.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    main()
