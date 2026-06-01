#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# trex_reachability.py — Phase 1 reachability test for SliceTAS.
#
# Sends ONE GTP-U uplink flow (Gold/qfi-mapped) from TRex port 0 (N3) toward the
# UPF, and counts what comes back decapsulated on TRex port 1 (N6). This proves
# the SliceTAS module is inserted and forwards traffic (passthrough) without
# breaking the pipeline.
#
# Packet layout matches the existing testbed (GNB->UPF outer, UE->DN inner).
#
# Run on the TRex host:
#   export PYTHONPATH=/opt/trex/v3.08/automation/trex_control_plane/interactive:$PYTHONPATH
#   python3 trex_reachability.py --duration 10 --mbps 50
#
# PASS criteria (printed at the end):
#   - rx_pkts on port 1 > 0 and close to tx_pkts (minus ramp), and
#   - opackets/ipackets stable (no error counters).

from __future__ import annotations
import argparse
import sys
import time

GNB_IP = "192.168.70.2"
UPF_N3_IP = "192.168.70.1"
DN_IP = "192.168.80.2"

# Single Gold flow for reachability (matches the testbed's slice 0).
TEID = 1
UE_IP = "10.250.0.1"
SRC_PORT = 10001
PG_ID = 1
PAYLOAD_BYTES = 128


def import_trex():
    try:
        from trex_stl_lib.api import (  # type: ignore
            STLClient, Ether, IP, UDP, STLPktBuilder, STLStream, STLTXCont,
            STLFlowLatencyStats,
        )
        from scapy.contrib.gtp import GTP_U_Header  # type: ignore
        return (STLClient, Ether, IP, UDP, STLPktBuilder, STLStream,
                STLTXCont, STLFlowLatencyStats, GTP_U_Header)
    except Exception as exc:
        raise SystemExit(
            "Could not import TRex STL libraries. Run on the TRex host and set:\n"
            "  export PYTHONPATH=/opt/trex/v3.08/automation/trex_control_plane/"
            "interactive:$PYTHONPATH\n"
            f"Original error: {exc}"
        )


def mbps_to_pps(mbps: float, packet_bytes: int, overhead: int = 20) -> int:
    wire = packet_bytes + overhead
    return max(1, int(round((mbps * 1_000_000.0) / (8.0 * wire))))


def build_stream(api, mbps: float):
    (_, Ether, IP, UDP, STLPktBuilder, STLStream, STLTXCont,
     STLFlowLatencyStats, GTP_U_Header) = api
    pkt = (
        Ether()
        / IP(src=GNB_IP, dst=UPF_N3_IP)
        / UDP(sport=2152, dport=2152, chksum=0)
        / GTP_U_Header(teid=TEID)
        / IP(src=UE_IP, dst=DN_IP)
        / UDP(sport=SRC_PORT, dport=5555, chksum=0)
        / ("X" * PAYLOAD_BYTES)
    )
    pps = mbps_to_pps(mbps, len(pkt))
    return STLStream(
        name=f"reach_gold_teid_{TEID}",
        packet=STLPktBuilder(pkt=pkt),
        mode=STLTXCont(pps=pps),
        flow_stats=STLFlowLatencyStats(pg_id=PG_ID),
    ), pps


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--sync-port", type=int, default=4501)
    p.add_argument("--tx-port", type=int, default=0, help="N3 uplink TX port")
    p.add_argument("--rx-port", type=int, default=1, help="N6 RX port")
    p.add_argument("--duration", type=float, default=10.0)
    p.add_argument("--mbps", type=float, default=50.0)
    p.add_argument("--force", action="store_true")
    args = p.parse_args()

    api = import_trex()
    STLClient = api[0]
    c = STLClient(server=args.host, sync_port=args.sync_port)
    c.connect()
    try:
        c.acquire(ports=[args.tx_port, args.rx_port], force=args.force)
        c.stop(ports=[args.tx_port, args.rx_port])
        c.reset(ports=[args.tx_port, args.rx_port])
        c.clear_stats()

        stream, pps = build_stream(api, args.mbps)
        c.add_streams(streams=[stream], ports=[args.tx_port])
        print(f"Sending 1 GTP-U flow @ ~{args.mbps} Mbps ({pps} pps) "
              f"on port {args.tx_port} for {args.duration}s")

        c.start(ports=[args.tx_port], duration=args.duration)
        c.wait_on_traffic(ports=[args.tx_port])

        stats = c.get_stats()
        tx = stats[args.tx_port]
        rx = stats[args.rx_port]
        tx_pkts = tx.get("opackets", 0)
        rx_pkts = rx.get("ipackets", 0)

        print("\n==== Reachability result ====")
        print(f"TX (port {args.tx_port}) opackets: {tx_pkts}")
        print(f"RX (port {args.rx_port}) ipackets: {rx_pkts}")
        if tx_pkts > 0 and rx_pkts > 0:
            ratio = rx_pkts / tx_pkts
            print(f"RX/TX ratio: {ratio:.3f}")
            if ratio > 0.90:
                print("PASS: traffic flows through SliceTAS (passthrough) to N6.")
            else:
                print("PARTIAL: packets arrive but ratio < 0.90 — check drops / "
                      "MBR / bottleneck limit.")
        else:
            print("FAIL: no packets received on N6. Check UPF pipeline, PFCP "
                  "sessions, and that SliceTAS is inserted/attached.")
    finally:
        try:
            c.stop(ports=[args.tx_port, args.rx_port])
        except Exception:
            pass
        try:
            c.release(ports=[args.tx_port, args.rx_port])
        except Exception:
            pass
        c.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
