#!/usr/bin/env python3
import struct
from scapy.all import Ether, IP, UDP, Raw, sendp

UE_N3_IFACE = "enp7s0np0"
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

inner = (
    IP(src=INNER_SRC, dst=INNER_DST)
    / UDP(sport=12345, dport=9000)
    / Raw(b"TAS-UPF-SLICE1-SMOKE")
)

inner_bytes = bytes(inner)
gtpu = struct.pack("!BBHI", 0x30, 0xFF, len(inner_bytes), UL_TEID)

pkt = (
    Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
    / IP(src=UE_N3_IP, dst=UPF_N3_IP)
    / UDP(sport=2152, dport=2152)
    / Raw(gtpu + inner_bytes)
)

print(
    f"TX GTP-U: {UE_N3_IP} -> {UPF_N3_IP}, "
    f"TEID={UL_TEID}, inner={INNER_SRC} -> {INNER_DST}"
)

sendp(pkt, iface=UE_N3_IFACE, count=1, verbose=False)
