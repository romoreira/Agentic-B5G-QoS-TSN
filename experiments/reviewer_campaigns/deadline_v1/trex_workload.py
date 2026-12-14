#!/usr/bin/env python3
"""
Dynamic TRex workload for the TAS-UPF paper campaign.

Traffic models:
- cbr: continuous periodic stream
- poisson: Poisson approximation via superposition of many low-rate
  periodic sources with independent random phases
- onoff: deterministic ON/OFF traffic using TRex multi-burst mode

Native latency probes remain separate continuous streams for every QFI.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import struct
import time
from pathlib import Path
from typing import Any

from trex_stl_lib.api import (
    STLClient,
    STLFlowLatencyStats,
    STLFlowStats,
    STLPktBuilder,
    STLStream,
    STLTXCont,
    STLTXMultiBurst,
)
from scapy.all import Ether, IP, UDP, Raw

TX_PORT = 0
RX_PORT = 1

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

FIXED_FRAME_BYTES = 14 + 20 + 8 + 8 + 20 + 8
MIN_FRAME_SIZE = FIXED_FRAME_BYTES + 16

LAT_PG_BASE = 1
BULK_PG_BASE = 128


def session(i: int) -> dict[str, Any]:
    if not (1 <= i <= 63):
        raise ValueError("session index must be 1..63")
    return {
        "slice_id": i,
        "qfi": i,
        "ul_teid": 10 * (i - 1) + 1,
        "inner_src": f"17.0.{i}.1",
        "sport": 12000 + i,
        "lat_pg_id": LAT_PG_BASE + i - 1,
        "bulk_pg_id": BULK_PG_BASE + i - 1,
    }


def safe_total(obj: Any) -> int:
    if obj is None:
        return 0
    if isinstance(obj, (int, float)):
        return int(obj)
    if isinstance(obj, dict):
        if "total" in obj:
            return int(obj["total"])
        return sum(
            int(v) for v in obj.values()
            if isinstance(v, (int, float))
        )
    return 0


def flow_total(flow: dict[str, Any] | None, key: str) -> int:
    return safe_total(flow.get(key)) if flow else 0


def make_packet(i: int, frame_size: int, latency_marker: bool) -> Ether:
    cfg = session(i)

    if frame_size < MIN_FRAME_SIZE:
        raise ValueError(f"packet size must be >= {MIN_FRAME_SIZE}")
    if frame_size > 1500:
        raise ValueError("packet size must be <= 1500")

    payload_len = frame_size - FIXED_FRAME_BYTES
    tag = b"TLAT" if latency_marker else b"TBUL"
    prefix = struct.pack("!4sBBH", tag, i, cfg["qfi"], 0)
    payload = prefix + b"\x00" * (payload_len - len(prefix))

    inner = (
        IP(
            src=cfg["inner_src"],
            dst=INNER_DST,
            id=0xFFFF if latency_marker else 0x1000 + i,
            tos=0x01 if latency_marker else 0x00,
        )
        / UDP(sport=cfg["sport"], dport=INNER_DPORT, chksum=0)
        / Raw(payload)
    )

    inner_bytes = bytes(inner)
    gtpu = struct.pack("!BBHI", 0x30, 0xFF, len(inner_bytes), cfg["ul_teid"])

    pkt = (
        Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
        / IP(src=UE_N3_IP, dst=UPF_N3_IP)
        / UDP(sport=2152, dport=2152, chksum=0)
        / Raw(gtpu + inner_bytes)
    )

    actual = len(bytes(pkt))
    if actual != frame_size:
        raise RuntimeError(
            f"requested={frame_size}, generated={actual}"
        )

    return pkt


def build_latency_stream(
    i: int,
    frame_size: int,
    latency_pps: float,
) -> STLStream:
    cfg = session(i)
    return STLStream(
        name=f"latency_slice{i}",
        packet=STLPktBuilder(pkt=make_packet(i, frame_size, True)),
        flow_stats=STLFlowLatencyStats(pg_id=cfg["lat_pg_id"]),
        mode=STLTXCont(pps=latency_pps),
    )


def build_cbr_bulk(
    i: int,
    frame_size: int,
    bulk_pps: float,
) -> tuple[list[STLStream], dict[str, Any]]:
    cfg = session(i)
    return [
        STLStream(
            name=f"bulk_cbr_slice{i}",
            packet=STLPktBuilder(pkt=make_packet(i, frame_size, False)),
            flow_stats=STLFlowStats(pg_id=cfg["bulk_pg_id"]),
            mode=STLTXCont(pps=bulk_pps),
        )
    ], {
        "bulk_stats_available": True,
        "model_detail": "continuous",
    }


def build_poisson_bulk(
    i: int,
    frame_size: int,
    bulk_pps: float,
    sources: int,
    rng: random.Random,
) -> tuple[list[STLStream], dict[str, Any]]:
    if sources < 4:
        raise ValueError("poisson_sources must be >= 4")

    per_source_pps = bulk_pps / sources
    if per_source_pps <= 0:
        return [], {
            "bulk_stats_available": False,
            "model_detail": "palm_khintchine_superposition",
            "poisson_sources": sources,
        }

    period_us = 1_000_000.0 / per_source_pps
    pkt = STLPktBuilder(pkt=make_packet(i, frame_size, False))

    streams = []
    for source_id in range(sources):
        streams.append(
            STLStream(
                name=f"bulk_poisson_slice{i}_src{source_id}",
                packet=pkt,
                mode=STLTXCont(pps=per_source_pps),
                isg=rng.uniform(0.0, period_us),
            )
        )

    return streams, {
        "bulk_stats_available": False,
        "model_detail": "palm_khintchine_superposition",
        "poisson_sources": sources,
        "per_source_pps": per_source_pps,
        "source_period_us": period_us,
    }


def build_onoff_bulk(
    i: int,
    frame_size: int,
    bulk_pps: float,
    duration_s: float,
    on_ms: float,
    off_ms: float,
    rng: random.Random,
) -> tuple[list[STLStream], dict[str, Any]]:
    cfg = session(i)

    if on_ms <= 0 or off_ms < 0:
        raise ValueError("invalid ON/OFF durations")

    cycle_ms = on_ms + off_ms
    duty = on_ms / cycle_ms
    on_pps = bulk_pps / duty

    pkts_per_burst = max(
        1,
        int(round(on_pps * (on_ms / 1000.0))),
    )
    count = max(
        2,
        int(math.ceil(duration_s / (cycle_ms / 1000.0))) + 4,
    )

    phase_us = rng.uniform(0.0, cycle_ms * 1000.0)

    return [
        STLStream(
            name=f"bulk_onoff_slice{i}",
            packet=STLPktBuilder(pkt=make_packet(i, frame_size, False)),
            flow_stats=STLFlowStats(pg_id=cfg["bulk_pg_id"]),
            mode=STLTXMultiBurst(
                pps=on_pps,
                pkts_per_burst=pkts_per_burst,
                count=count,
                ibg=off_ms * 1000.0,
            ),
            isg=phase_us,
        )
    ], {
        "bulk_stats_available": True,
        "model_detail": "multi_burst_onoff",
        "on_ms": on_ms,
        "off_ms": off_ms,
        "duty_cycle": duty,
        "on_pps": on_pps,
        "pkts_per_burst": pkts_per_burst,
        "burst_count": count,
        "initial_phase_us": phase_us,
    }


def build_bulk_streams(
    model: str,
    i: int,
    frame_size: int,
    bulk_pps: float,
    duration_s: float,
    poisson_sources: int,
    on_ms: float,
    off_ms: float,
    rng: random.Random,
) -> tuple[list[STLStream], dict[str, Any]]:
    if bulk_pps <= 0:
        return [], {
            "bulk_stats_available": False,
            "model_detail": "zero_bulk",
        }

    if model == "cbr":
        return build_cbr_bulk(i, frame_size, bulk_pps)

    if model == "poisson":
        return build_poisson_bulk(
            i, frame_size, bulk_pps, poisson_sources, rng
        )

    if model == "onoff":
        return build_onoff_bulk(
            i, frame_size, bulk_pps, duration_s, on_ms, off_ms, rng
        )

    raise ValueError(f"unknown traffic model: {model}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--server", default="localhost")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--packet-size", type=int, default=512)
    ap.add_argument("--aggregate-mbps", type=float)
    ap.add_argument("--weights-json", default="")
    ap.add_argument("--latency-total-pps", type=float, default=2991.0)
    ap.add_argument(
        "--traffic-model",
        choices=["cbr", "poisson", "onoff"],
        default="cbr",
    )
    ap.add_argument("--seed", type=int, default=851)
    ap.add_argument("--poisson-sources", type=int, default=64)
    ap.add_argument("--on-ms", type=float, default=20.0)
    ap.add_argument("--off-ms", type=float, default=20.0)
    ap.add_argument("--out", default="")
    ap.add_argument("--label", default="run")
    args = ap.parse_args()

    if args.check:
        print("TRex paper workload import OK")
        print("traffic models: cbr, poisson, onoff")
        return

    if not (1 <= args.k <= 63):
        raise SystemExit("--k must be 1..63")
    if args.aggregate_mbps is None or args.aggregate_mbps <= 0:
        raise SystemExit("--aggregate-mbps must be > 0")
    if not args.out:
        raise SystemExit("--out is required")

    if args.weights_json:
        weights = [float(x) for x in json.loads(args.weights_json)]
    else:
        weights = [1.0] * args.k

    if (
        len(weights) != args.k
        or any(x < 0 for x in weights)
        or sum(weights) <= 0
    ):
        raise SystemExit("weights must contain K non-negative values")

    sw = sum(weights)
    class_mbps = {
        i: args.aggregate_mbps * weights[i - 1] / sw
        for i in range(1, args.k + 1)
    }

    latency_pps_per_class = args.latency_total_pps / args.k

    client = STLClient(server=args.server, verbose_level="error")
    result: dict[str, Any] = {
        "label": args.label,
        "k": args.k,
        "duration_s": args.duration,
        "packet_size": args.packet_size,
        "aggregate_mbps": args.aggregate_mbps,
        "latency_total_pps": args.latency_total_pps,
        "traffic_model": args.traffic_model,
        "seed": args.seed,
        "poisson_sources": args.poisson_sources,
        "on_ms": args.on_ms,
        "off_ms": args.off_ms,
        "slices": [],
    }

    try:
        client.connect()
        client.reset(ports=[TX_PORT, RX_PORT])
        client.set_service_mode(
            ports=[TX_PORT, RX_PORT],
            enabled=False,
        )

        streams: list[STLStream] = []
        rate_meta: dict[int, dict[str, Any]] = {}

        for i in range(1, args.k + 1):
            target_pps = (
                class_mbps[i] * 1_000_000.0
                / (args.packet_size * 8.0)
            )
            class_latency_pps = min(
                latency_pps_per_class,
                max(1.0, target_pps * 0.10),
            )
            bulk_pps = max(0.0, target_pps - class_latency_pps)

            rng = random.Random(args.seed + i * 1009)

            bulk_streams, model_meta = build_bulk_streams(
                args.traffic_model,
                i,
                args.packet_size,
                bulk_pps,
                args.duration,
                args.poisson_sources,
                args.on_ms,
                args.off_ms,
                rng,
            )

            streams.extend(bulk_streams)
            streams.append(
                build_latency_stream(
                    i, args.packet_size, class_latency_pps
                )
            )

            rate_meta[i] = {
                "target_pps": target_pps,
                "bulk_pps": bulk_pps,
                "latency_pps": class_latency_pps,
                "bulk_tx_packets_expected": int(
                    round(bulk_pps * args.duration)
                ),
                **model_meta,
            }

        client.add_streams(streams=streams, ports=[TX_PORT])
        client.clear_stats(ports=[TX_PORT, RX_PORT])
        client.clear_pgid_stats()

        client.start(
            ports=[TX_PORT],
            duration=args.duration,
            force=True,
        )
        client.wait_on_traffic(ports=[TX_PORT])
        time.sleep(0.5)

        pg_ids = []
        for i in range(1, args.k + 1):
            cfg = session(i)
            pg_ids.append(cfg["lat_pg_id"])
            if rate_meta[i]["bulk_stats_available"]:
                pg_ids.append(cfg["bulk_pg_id"])

        pg = client.get_pgid_stats(pg_ids)
        ports = client.get_stats(ports=[TX_PORT, RX_PORT])

        tx = ports.get(TX_PORT, {})
        rx = ports.get(RX_PORT, {})

        tx_packets = int(tx.get("opackets", 0))
        rx_packets = int(rx.get("ipackets", 0))

        result["port_stats"] = {
            "tx_opackets": tx_packets,
            "tx_obytes": int(tx.get("obytes", 0)),
            "rx_ipackets": rx_packets,
            "rx_ibytes": int(rx.get("ibytes", 0)),
            "packet_loss_ratio": (
                max(0.0, (tx_packets - rx_packets) / tx_packets)
                if tx_packets else None
            ),
        }

        flow_stats = pg.get("flow_stats", {})
        lat_stats = pg.get("latency", {})

        for i in range(1, args.k + 1):
            cfg = session(i)

            bulk = (
                flow_stats.get(cfg["bulk_pg_id"], {})
                if rate_meta[i]["bulk_stats_available"]
                else {}
            )
            lat_flow = flow_stats.get(cfg["lat_pg_id"], {})
            lat_obj = lat_stats.get(cfg["lat_pg_id"], {}) or {}
            lat = lat_obj.get("latency", {}) or {}
            err = lat_obj.get("err_cntrs", {}) or {}

            result["slices"].append(
                {
                    "slice_id": i,
                    "qfi": i,
                    "ul_teid": cfg["ul_teid"],
                    "inner_src": cfg["inner_src"],
                    "target_mbps": class_mbps[i],
                    "traffic_model": args.traffic_model,
                    **rate_meta[i],
                    "bulk_tx_packets": (
                        flow_total(bulk, "tx_pkts")
                        if rate_meta[i]["bulk_stats_available"]
                        else None
                    ),
                    "bulk_rx_packets": (
                        flow_total(bulk, "rx_pkts")
                        if rate_meta[i]["bulk_stats_available"]
                        else None
                    ),
                    "latency_tx_packets": flow_total(
                        lat_flow, "tx_pkts"
                    ),
                    "latency_rx_packets": flow_total(
                        lat_flow, "rx_pkts"
                    ),
                    "latency_avg_us": lat.get("average"),
                    "latency_min_us": lat.get("total_min"),
                    "latency_max_us": lat.get("total_max"),
                    "latency_jitter_us": lat.get("jitter"),
                    "latency_dropped": err.get("dropped", 0),
                    "latency_ooo": err.get("out_of_order", 0),
                    "latency_dup": err.get("dup", 0),
                }
            )

    finally:
        try:
            client.remove_all_streams(ports=[TX_PORT])
        except Exception:
            pass
        try:
            client.disconnect()
        except Exception:
            pass

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    tmp.replace(out)


if __name__ == "__main__":
    main()
