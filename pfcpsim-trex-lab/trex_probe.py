"""TAS-UPF probe streams with a unique per-packet probe ID.

Same sessions, addresses, ports and TEIDs as trex_tas.py, but each packet's
inner UDP payload begins with the 16-byte probe header defined in
upf/bess-custom/core/modules/tas_probe.h:

    magic "TSNP" | version 1 | qfi_hint | 0x0000 | run_tag | probe_id

probe_id is written by the TRex field engine:
    (session_id << 26) | (phase_stream << 20) | n
with n incrementing per packet. A single increasing variable stays unique
when TRex splits a stream across DP cores (each core receives a disjoint
sub-range). Sessions 1..63, up to 64 phase streams per session, 2**20 IDs
per stream. Session i follows the dynamic-slice convention of
start-slices-dynamic.sh: QFI i, UL TEID 10*(i-1)+1, UE 17.0.i.1.

--phase-streams P reproduces the node-ue capture_3classes.py option: each
session is split into P equal-rate single bursts, stream p delayed by
isg = p * cycle_us / P, staggering arrivals over the cycle.

Both UDP checksums are sent as zero, which IPv4 permits. This keeps them
valid while the field engine rewrites the payload. BESS's software verifier
(L4Checksum, hwcksum=false) accepts a zero UDP checksum; the preflight
checks the UPF checksum-failure sinks for drops.
"""

from trex_stl_lib.api import *  # noqa: F401,F403  (STLStream, STLPktBuilder, ...)
from scapy.all import Ether, IP, UDP, Raw
import argparse
import struct

UE_N3_MAC = "02:00:00:00:00:01"   # set by the caller from fabric-topology.env
UPF_N3_MAC = "02:00:00:00:00:02"  # set by the caller from fabric-topology.env

UE_N3_IP = "10.10.10.2"
UPF_N3_IP = "10.10.10.1"

INNER_DST = "10.20.20.2"
INNER_DPORT = 9000

PROBE_MAGIC = 0x54534E50
PROBE_VERSION = 1
PROBE_HEADER_BYTES = 16
PROBE_ID_OFFSET_IN_PAYLOAD = 12
ID_SESSION_SHIFT = 26
ID_PHASE_SHIFT = 20
ID_STREAM_RANGE = 1 << ID_PHASE_SHIFT
MAX_PHASE_STREAMS = 1 << (ID_SESSION_SHIFT - ID_PHASE_SHIFT)
MAX_SESSIONS = 63
BACKGROUND_DPORT = 9001


def session(i):
    if not 1 <= i <= MAX_SESSIONS:
        raise ValueError("session index must be 1..63")
    base = 10 * (i - 1) + 1
    return {"base_id": base, "ul_teid": base, "qfi": i,
            "inner_src": f"17.0.{i}.1"}


class _Sessions(dict):
    def __missing__(self, i):
        return session(i)


SESSIONS = _Sessions({i: session(i) for i in (1, 2, 3)})


def legacy_payload_bytes(sid):
    """Inner payload length used by trex_tas.py, for frame-size parity."""
    if sid > 3:
        return 40
    cfg = SESSIONS[sid]
    return len(
        f"TAS-UPF:SESSION={sid}:BASEID={cfg['base_id']}:"
        f"TEID={cfg['ul_teid']}:QFI={cfg['qfi']}"
    )


FIXED_FRAME_BYTES = 14 + 20 + 8 + 8 + 20 + 8  # Eth/IP/UDP/GTP-U/IP/UDP


def build_background_packet(sid, frame_bytes):
    """Non-probe GTP-U packet for session sid (inner UDP dport 9001)."""
    cfg = SESSIONS[sid]
    payload_bytes = frame_bytes - FIXED_FRAME_BYTES
    if payload_bytes < 0 or frame_bytes > 1500:
        raise ValueError(f"background frame must be in [{FIXED_FRAME_BYTES}, 1500]")
    inner = (IP(src=cfg["inner_src"], dst=INNER_DST)
             / UDP(sport=13000 + sid, dport=BACKGROUND_DPORT, chksum=0)
             / Raw(bytes(payload_bytes)))
    inner_bytes = bytes(inner)
    gtpu = struct.pack("!BBHI", 0x30, 0xFF, len(inner_bytes), cfg["ul_teid"])
    pkt = (Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
           / IP(src=UE_N3_IP, dst=UPF_N3_IP)
           / UDP(sport=2152, dport=2152, chksum=0)
           / Raw(gtpu + inner_bytes))
    assert len(bytes(pkt)) == frame_bytes
    return pkt


def probe_id_base(sid, phase=0):
    return (sid << ID_SESSION_SHIFT) | (phase << ID_PHASE_SHIFT)


def stream_plan(sessions, total, phase_streams, pps, cycle_us=1000.0):
    """List of dicts describing every TRex stream (also written to meta)."""
    if phase_streams <= 0 or phase_streams > MAX_PHASE_STREAMS:
        raise ValueError(f"--phase-streams must be in [1, {MAX_PHASE_STREAMS}]")
    if total <= 0 or total % phase_streams:
        raise ValueError("--total must be positive and divisible by --phase-streams")
    count = total // phase_streams
    if count >= ID_STREAM_RANGE:
        raise ValueError("too many packets per stream for the probe ID layout")
    return [
        {"session": sid, "phase": p, "probe_id_base": probe_id_base(sid, p),
         "count": count, "pps": pps / phase_streams,
         "isg_us": p * cycle_us / phase_streams}
        for sid in sessions for p in range(phase_streams)
    ]


def build_probe_packet(sid, run_tag, payload_bytes=None, frame_bytes=None):
    """Return (scapy packet, absolute byte offset of probe_id in the frame).

    frame_bytes, if given, sets the whole Ethernet frame (without FCS) and
    overrides payload_bytes.
    """
    cfg = SESSIONS[sid]
    if frame_bytes is not None:
        payload_bytes = frame_bytes - FIXED_FRAME_BYTES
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
        parser.add_argument("--session", default="all",
                            help="'all' (1,2,3), one index, or a comma list")
        parser.add_argument("--pps", type=float, default=1000.0,
                            help="Packets/s per session")
        parser.add_argument("--total", type=int, default=1000,
                            help="Packets per session")
        parser.add_argument("--run-tag", type=lambda v: int(v, 0), required=True,
                            help="32-bit tag written into every probe")
        parser.add_argument("--payload-bytes", type=int, default=None,
                            help="Inner UDP payload size (default: legacy size)")
        parser.add_argument("--phase-streams", type=int, default=1,
                            help="Stagger this many equal-rate streams per session")
        parser.add_argument("--cycle-us", type=float, default=1000.0,
                            help="Cycle over which phase streams are staggered")
        args = parser.parse_args(tunables)

        selected = ([1, 2, 3] if args.session == "all"
                    else [int(x) for x in args.session.split(",")])
        streams = []
        for st in stream_plan(selected, args.total, args.phase_streams,
                              args.pps, args.cycle_us):
            sid = st["session"]
            cfg = SESSIONS[sid]
            pkt, id_offset = build_probe_packet(sid, args.run_tag,
                                                args.payload_bytes)
            base = st["probe_id_base"]
            vm = STLScVmRaw([
                STLVmFlowVar(name="probe_id", min_value=base,
                             max_value=base + ID_STREAM_RANGE - 1, size=4,
                             op="inc", step=1),
                STLVmWrFlowVar(fv_name="probe_id", pkt_offset=id_offset),
            ])
            streams.append(STLStream(
                name=f"probe_session{sid}_qfi{cfg['qfi']}_phase{st['phase']}",
                packet=STLPktBuilder(pkt=pkt, vm=vm),
                mode=STLTXSingleBurst(total_pkts=st["count"], pps=st["pps"]),
                isg=st["isg_us"],
            ))
        return streams


def register():
    return STLTasProbe()
