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

UL_TEID = 1
INNER_SRC = "17.0.1.1"
INNER_DST = "10.20.20.2"
INNER_DPORT = 9000


class STLSlice1(object):

    def get_streams(self, tunables, **kwargs):
        parser = argparse.ArgumentParser(
            description="Slice1 GTP-U: UE N3 -> UPF -> UE RETURN"
        )
        parser.add_argument("--pps", type=float, default=1000.0)
        parser.add_argument("--total", type=int, default=10000)
        args = parser.parse_args(tunables)

        inner = (
            IP(src=INNER_SRC, dst=INNER_DST)
            / UDP(sport=12345, dport=INNER_DPORT)
            / Raw(b"TAS-UPF-SLICE1-TREX")
        )

        inner_bytes = bytes(inner)
        gtpu = struct.pack(
            "!BBHI",
            0x30,
            0xFF,
            len(inner_bytes),
            UL_TEID,
        )

        pkt = (
            Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
            / IP(src=UE_N3_IP, dst=UPF_N3_IP)
            / UDP(sport=2152, dport=2152)
            / Raw(gtpu + inner_bytes)
        )

        return [
            STLStream(
                packet=STLPktBuilder(pkt=pkt),
                mode=STLTXSingleBurst(
                    total_pkts=args.total,
                    pps=args.pps,
                ),
            )
        ]


def register():
    return STLSlice1()
