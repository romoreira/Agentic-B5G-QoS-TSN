#!/usr/bin/env python3
"""Send uniquely identified TAS-UPF probes and capture them at the TRex TX.

Run on node-ue with the rebuilt TRex server already running. This is the
probe-ID counterpart of capture_3classes.py (left unchanged so the completed
campaign stays reproducible). It writes a metadata JSON that the joiner uses
to check that every expected probe ID was sent.
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sys
import time

import trex.stl as stl
import trex.stl.api as api
from trex.stl.api import STLClient


def topology(path):
    result = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if separator:
            words = shlex.split(value)
            if len(words) == 1:
                result[key] = words[0]
    for key in ("UE_N3_MAC", "UPF_N3_MAC"):
        if key not in result:
            raise ValueError(f"Missing {key} in {path}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True,
                        help="Unique capture name, without extension")
    parser.add_argument("--pps", type=float, default=100.0, help="Packets/s per QFI")
    parser.add_argument("--total", type=int, default=100, help="Packets per QFI")
    parser.add_argument("--session", choices=["1", "2", "3", "all"], default="all")
    parser.add_argument("--run-tag", type=lambda v: int(v, 0), default=None,
                        help="32-bit run tag (default: random)")
    parser.add_argument("--payload-bytes", type=int, default=None,
                        help="Inner UDP payload bytes (default: legacy size)")
    parser.add_argument("--phase-streams", type=int, default=1,
                        help="Stagger this many equal-rate streams over the cycle")
    parser.add_argument("--cycle-us", type=float, default=1000.0)
    parser.add_argument("--tx-only", action="store_true",
                        help="Capture only N3 TX; RETURN RX is captured by the Linux NIC")
    parser.add_argument("--meta", type=Path, required=True,
                        help="Where to write the run metadata JSON")
    parser.add_argument("--server", default="127.0.0.1")
    parser.add_argument("--topology", type=Path, default=Path(os.environ.get(
        "FABRIC_TOPOLOGY_CONFIG", str(Path.home() / "fabric-topology.env"))))
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        parser.error("--name must contain only letters, digits, underscores and hyphens")
    if args.pps <= 0 or args.total <= 0:
        parser.error("--pps and --total must be positive")
    run_tag = args.run_tag if args.run_tag is not None else secrets.randbits(32)
    if not 0 < run_tag < 2**32:
        parser.error("--run-tag must be a non-zero 32-bit value")

    sys.modules["trex_stl_lib"] = stl
    sys.modules["trex_stl_lib.api"] = api
    profile_path = Path(__file__).resolve().parents[1] / "pfcpsim-trex-lab/trex_probe.py"
    spec = importlib.util.spec_from_file_location("tas_probe_profile", profile_path)
    profile = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(profile)
    config = topology(args.topology)
    profile.UE_N3_MAC = config["UE_N3_MAC"]
    profile.UPF_N3_MAC = config["UPF_N3_MAC"]

    tunables = ["--session", args.session, "--pps", str(args.pps),
                "--total", str(args.total), "--run-tag", hex(run_tag),
                "--phase-streams", str(args.phase_streams),
                "--cycle-us", str(args.cycle_us)]
    if args.payload_bytes is not None:
        tunables += ["--payload-bytes", str(args.payload_bytes)]
    streams = profile.register().get_streams(tunables)

    sessions = [1, 2, 3] if args.session == "all" else [int(args.session)]
    plan = profile.stream_plan(sessions, args.total, args.phase_streams,
                               args.pps, args.cycle_us)
    meta = {
        "name": args.name,
        "run_tag": run_tag,
        "pps_per_session": args.pps,
        "total_per_session": args.total,
        "sessions": {
            str(sid): {
                "qfi": profile.SESSIONS[sid]["qfi"],
                "teid": profile.SESSIONS[sid]["ul_teid"],
                "probe_id_base": profile.probe_id_base(sid),
                "frame_bytes": len(bytes(profile.build_probe_packet(
                    sid, run_tag, args.payload_bytes)[0])),
            }
            for sid in sessions
        },
        "phase_streams": args.phase_streams,
        "cycle_us": args.cycle_us,
        "tx_only": args.tx_only,
        "streams": plan,
        "id_session_shift": profile.ID_SESSION_SHIFT,
        "profile": str(profile_path),
        "server_capture": f"tmp/{args.name}.pcapng",
    }

    client = STLClient(server=args.server)
    client.connect()
    capture = None
    try:
        ports = [0] if args.tx_only else [0, 1]
        client.reset(ports=ports)
        client.set_service_mode(ports=ports)
        capture = client.start_capture(
            tx_ports=[0], rx_ports=[] if args.tx_only else [1],
            limit=(3 if args.tx_only else 6) * args.total * len(sessions) + 100,
            mode="fixed", endpoint=f"file:///tmp/{args.name}.pcapng",
            bpf_filter="udp and dst port 2152" if args.tx_only else
                       "udp and (dst port 2152 or dst port 9000)",
        )
        meta["tx_start_realtime_ns"] = time.time_ns()
        client.add_streams(streams, ports=[0])
        client.start(ports=[0], force=True)
        client.wait_on_traffic(ports=[0])
        meta["tx_end_realtime_ns"] = time.time_ns()
        time.sleep(1)
        client.stop_capture(capture["id"])
        capture = None
        meta["trex_port0_stats"] = client.get_stats(ports=[0]).get(0, {})
    finally:
        if capture is not None:
            client.stop_capture(capture["id"])
        client.disconnect()

    args.meta.write_text(json.dumps(meta, indent=2, default=str) + "\n")
    print(f"Server-side capture: tmp/{args.name}.pcapng")
    print(f"run_tag=0x{run_tag:08x} meta={args.meta}")


if __name__ == "__main__":
    main()
