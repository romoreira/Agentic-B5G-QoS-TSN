"""TAS-UPF probe streams with a unique per-packet probe ID.

Same sessions, addresses, ports and TEIDs as trex_tas.py, but each packet's
inner UDP payload begins with the 16-byte probe header defined in
upf/bess-custom/core/modules/tas_probe.h:

    magic "TSNP" | version 1 | qfi_hint | 0x0000 | run_tag | probe_id

probe_id is written by the TRex field engine: (session_id << 28) + n, with
n incrementing per packet. A single increasing variable stays unique when
TRex splits a stream across DP cores (each core receives a disjoint
sub-range). The range is 2**28 IDs per session, far above any run length.

Both UDP checksums are sent as zero, which IPv4 permits. This keeps them
valid while the field engine rewrites the payload. BESS's software verifier
(L4Checksum, hwcksum=false) accepts a zero UDP checksum; the preflight
checks the UPF checksum-failure sinks for drops.
"""

from trex_stl_lib.api import *  # noqa: F401,F403  (STLStream, STLPktBuilder, ...)
from scapy.all import Ether, IP, UDP, Raw
import argparse
import struct

UE_N3_MAC = "08:c0:eb:4e:b6:ba"   # overwritten from fabric-topology.env
UPF_N3_MAC = "10:70:fd:e5:cd:f0"  # overwritten from fabric-topology.env

UE_N3_IP = "10.10.10.2"
UPF_N3_IP = "10.10.10.1"

INNER_DST = "10.20.20.2"
INNER_DPORT = 9000

PROBE_MAGIC = 0x54534E50
PROBE_VERSION = 1
PROBE_HEADER_BYTES = 16
PROBE_ID_OFFSET_IN_PAYLOAD = 12
ID_SESSION_SHIFT = 28
ID_RANGE = 1 << ID_SESSION_SHIFT

SESSIONS = {
    1: {"base_id": 1, "ul_teid": 1, "qfi": 1, "inner_src": "17.0.1.1"},
    2: {"base_id": 11, "ul_teid": 11, "qfi": 2, "inner_src": "17.0.2.1"},
    3: {"base_id": 21, "ul_teid": 21, "qfi": 3, "inner_src": "17.0.3.1"},
}


def legacy_payload_bytes(sid):
    """Inner payload length used by trex_tas.py, for frame-size parity."""
    cfg = SESSIONS[sid]
    return len(
        f"TAS-UPF:SESSION={sid}:BASEID={cfg['base_id']}:"
        f"TEID={cfg['ul_teid']}:QFI={cfg['qfi']}"
    )


def probe_id_base(sid):
    return sid << ID_SESSION_SHIFT


def build_probe_packet(sid, run_tag, payload_bytes=None):
    """Return (scapy packet, absolute byte offset of probe_id in the frame)."""
    cfg = SESSIONS[sid]
    if payload_bytes is None:
        payload_bytes = legacy_payload_bytes(sid)
    if payload_bytes < PROBE_HEADER_BYTES:
        raise ValueError(f"payload must be at least {PROBE_HEADER_BYTES} bytes")

    header = struct.pack("!IBBHII", PROBE_MAGIC, PROBE_VERSION, cfg["qfi"],
                         0, run_tag & 0xFFFFFFFF, 0)
    payload = header + bytes(payload_bytes - PROBE_HEADER_BYTES)

    inner = (IP(src=cfg["inner_src"], dst=INNER_DST)
             / UDP(sport=12000 + sid, dport=INNER_DPORT, chksum=0)
             / Raw(payload))
    inner_bytes = bytes(inner)

    gtpu = struct.pack("!BBHI", 0x30, 0xFF, len(inner_bytes), cfg["ul_teid"])

    pkt = (Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
           / IP(src=UE_N3_IP, dst=UPF_N3_IP)
           / UDP(sport=2152, dport=2152, chksum=0)
           / Raw(gtpu + inner_bytes))

    frame = bytes(pkt)
    id_offset = len(frame) - payload_bytes + PROBE_ID_OFFSET_IN_PAYLOAD
    if frame[id_offset - 12:id_offset - 8] != struct.pack("!I", PROBE_MAGIC):
        raise AssertionError("probe header offset computation is wrong")
    return pkt, id_offset


class STLTasProbe(object):

    def get_streams(self, tunables, **kwargs):
        parser = argparse.ArgumentParser(description="TAS-UPF probe generator")
        parser.add_argument("--session", choices=["1", "2", "3", "all"],
                            default="all")
        parser.add_argument("--pps", type=float, default=1000.0,
                            help="Packets/s per session")
        parser.add_argument("--total", type=int, default=1000,
                            help="Packets per session")
        parser.add_argument("--run-tag", type=lambda v: int(v, 0), required=True,
                            help="32-bit tag written into every probe")
        parser.add_argument("--payload-bytes", type=int, default=None,
                            help="Inner UDP payload size (default: legacy size)")
        args = parser.parse_args(tunables)

        if args.total <= 0 or args.total >= ID_RANGE:
            raise ValueError("--total must be in [1, 2**28)")

        selected = [1, 2, 3] if args.session == "all" else [int(args.session)]
        streams = []
        for sid in selected:
            cfg = SESSIONS[sid]
            pkt, id_offset = build_probe_packet(sid, args.run_tag,
                                                args.payload_bytes)
            base = probe_id_base(sid)
            vm = STLScVmRaw([
                STLVmFlowVar(name="probe_id", min_value=base,
                             max_value=base + ID_RANGE - 1, size=4, op="inc",
                             step=1),
                STLVmWrFlowVar(fv_name="probe_id", pkt_offset=id_offset),
            ])
            streams.append(STLStream(
                name=f"probe_session{sid}_qfi{cfg['qfi']}",
                packet=STLPktBuilder(pkt=pkt, vm=vm),
                mode=STLTXSingleBurst(total_pkts=args.total, pps=args.pps),
            ))
        return streams


def register():
    return STLTasProbe()
