#!/usr/bin/env python3
import struct
from scapy.all import Ether, IP, UDP, Raw, sendp

UE_N3_IFACE = "enp7s0np0"
UE_N3_MAC = "08:c0:eb:4e:b6:ba"
UPF_N3_MAC = "10:70:fd:e5:cd:f0"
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
