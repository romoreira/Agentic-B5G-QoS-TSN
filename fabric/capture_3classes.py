#!/usr/bin/env python3
"""Capture three PFCP/QFI streams with the rebuilt TRex endpoint clock."""

import argparse
import importlib.util
import os
from pathlib import Path
import re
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
    parser.add_argument("--name", required=True, help="Unique capture name, without extension")
    parser.add_argument("--pps", type=float, default=100.0, help="Packets/s per QFI")
    parser.add_argument("--total", type=int, default=100, help="Packets per QFI")
    parser.add_argument("--server", default="127.0.0.1")
    parser.add_argument("--topology", type=Path, default=Path(os.environ.get(
        "FABRIC_TOPOLOGY_CONFIG", str(Path.home() / "fabric-topology.env"))))
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        parser.error("--name must contain only letters, digits, underscores and hyphens")
    if args.pps <= 0 or args.total <= 0:
        parser.error("--pps and --total must be positive")

    sys.modules["trex_stl_lib"] = stl
    sys.modules["trex_stl_lib.api"] = api
    profile_path = Path(__file__).resolve().parents[1] / "pfcpsim-trex-lab/trex_tas.py"
    spec = importlib.util.spec_from_file_location("tas_profile", profile_path)
    profile = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(profile)
    config = topology(args.topology)
    profile.UE_N3_MAC = config["UE_N3_MAC"]
    profile.UPF_N3_MAC = config["UPF_N3_MAC"]
    streams = profile.register().get_streams([
        "--session", "all", "--pps", str(args.pps), "--total", str(args.total)
    ])

    client = STLClient(server=args.server)
    client.connect()
    capture = None
    try:
        client.reset(ports=[0, 1])
        client.set_service_mode(ports=[0, 1])
        capture = client.start_capture(
            tx_ports=[0], rx_ports=[1], limit=6 * args.total + 100,
            mode="fixed", endpoint=f"file:///tmp/{args.name}.pcapng",
            bpf_filter="udp and (dst port 2152 or dst port 9000)",
        )
        client.add_streams(streams, ports=[0])
        client.start(ports=[0], force=True)
        client.wait_on_traffic(ports=[0])
        time.sleep(1)
        client.stop_capture(capture["id"])
        capture = None
        print(f"Server-side capture: tmp/{args.name}.pcapng")
    finally:
        if capture is not None:
            client.stop_capture(capture["id"])
        client.disconnect()


if __name__ == "__main__":
    main()
