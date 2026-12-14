from trex_stl_lib.api import *
from scapy.all import Ether, IP, UDP, Raw
import argparse
import struct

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
    },
    2: {
        "base_id": 11,
        "ul_teid": 11,
        "qfi": 2,
        "inner_src": "17.0.2.1",
    },
    3: {
        "base_id": 21,
        "ul_teid": 21,
        "qfi": 3,
        "inner_src": "17.0.3.1",
    },
}


class STLTasUPF(object):

    def _packet(self, sid):
        cfg = SESSIONS[sid]

        payload = (
            f"TAS-UPF:"
            f"SESSION={sid}:"
            f"BASEID={cfg['base_id']}:"
            f"TEID={cfg['ul_teid']}:"
            f"QFI={cfg['qfi']}"
        ).encode()

        inner = (
            IP(src=cfg["inner_src"], dst=INNER_DST)
            / UDP(
                sport=12000 + sid,
                dport=INNER_DPORT
            )
            / Raw(payload)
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

        return (
            Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
            / IP(src=UE_N3_IP, dst=UPF_N3_IP)
            / UDP(
                sport=2152,
                dport=2152
            )
            / Raw(gtpu + inner_bytes)
        )

    def get_streams(self, tunables, **kwargs):
        parser = argparse.ArgumentParser(
            description="TAS-UPF GTP-U traffic generator"
        )

        parser.add_argument(
            "--session",
            choices=["1", "2", "3", "all"],
            default="1",
        )

        parser.add_argument(
            "--pps",
            type=float,
            default=1000.0,
            help="Packets/s per session",
        )

        parser.add_argument(
            "--total",
            type=int,
            default=10000,
            help="Packets per session",
        )

        args = parser.parse_args(tunables)

        if args.session == "all":
            selected = [1, 2, 3]
        else:
            selected = [int(args.session)]

        streams = []

        for sid in selected:
            cfg = SESSIONS[sid]

            streams.append(
                STLStream(
                    name=f"session{sid}_qfi{cfg['qfi']}",
                    packet=STLPktBuilder(
                        pkt=self._packet(sid)
                    ),
                    mode=STLTXSingleBurst(
                        total_pkts=args.total,
                        pps=args.pps,
                    ),
                )
            )

        return streams


def register():
    return STLTasUPF()
