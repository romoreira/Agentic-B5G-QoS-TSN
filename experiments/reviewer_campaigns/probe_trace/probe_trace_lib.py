"""Readers for TAS-UPF probe captures and TasQueue trace dumps (stdlib only).

Mirrors upf/bess-custom/core/modules/tas_probe.h (probe header parser) and
tas_trace_format.h (binary trace layout). Keep the three in sync.
"""

import struct
from collections import namedtuple

PROBE_MAGIC = 0x54534E50
PROBE_VERSION = 1
PROBE_HEADER_BYTES = 16
GTPU_PORT = 2152

EVENT_NAMES = {
    0: "unwritten",
    1: "released",
    2: "released_late",
    3: "passthrough",
    4: "drop_late",
    5: "drop_queue_full",
    6: "drop_unknown_class",
    7: "drop_no_schedule",
}
FORWARDED_EVENTS = {1, 2, 3}
FLAG_PROBE_VALID = 1
FLAG_ENCAPSULATED = 2
FLAG_Q_VALID = 4

Probe = namedtuple("Probe", "run_tag probe_id qfi_hint encapsulated")


# --------------------------------------------------------------------------
# Probe header parser (same rules as tas_probe::ParseFrame)
# --------------------------------------------------------------------------

def _ipv4_udp(buf, length, off):
    if off + 20 > length:
        return None
    vihl = buf[off]
    if vihl >> 4 != 4:
        return None
    ihl = (vihl & 0x0F) * 4
    if ihl < 20 or off + ihl + 8 > length:
        return None
    if struct.unpack_from("!H", buf, off + 6)[0] & 0x3FFF:
        return None
    if buf[off + 9] != 17:
        return None
    ip_end = min(off + struct.unpack_from("!H", buf, off + 2)[0], length)
    u = off + ihl
    if u + 8 > ip_end:
        return None
    u_end = min(u + struct.unpack_from("!H", buf, u + 4)[0], ip_end)
    if u_end < u + 8:
        return None
    return u, u_end


def _skip_gtpu(buf, end, off):
    if off + 8 > end:
        return None
    flags = buf[off]
    if flags >> 5 != 1 or not flags & 0x10 or buf[off + 1] != 0xFF:
        return None
    p = off + 8
    if flags & 0x07:
        if p + 4 > end:
            return None
        nxt = buf[p + 3]
        p += 4
        if flags & 0x04:
            guard = 0
            while nxt != 0:
                guard += 1
                if guard > 16 or p + 1 > end:
                    return None
                ext_len = buf[p] * 4
                if ext_len == 0 or p + ext_len > end:
                    return None
                nxt = buf[p + ext_len - 1]
                p += ext_len
    return p


def parse_probe(frame):
    """Return Probe for an Ethernet frame carrying a probe header, else None."""
    length = len(frame)
    if length < 14:
        return None
    off = 12
    ethertype = struct.unpack_from("!H", frame, off)[0]
    tags = 0
    while ethertype in (0x8100, 0x88A8) and tags < 2:
        off += 4
        if off + 2 > length:
            return None
        ethertype = struct.unpack_from("!H", frame, off)[0]
        tags += 1
    if ethertype != 0x0800:
        return None
    off += 2
    r = _ipv4_udp(frame, length, off)
    if r is None:
        return None
    u, u_end = r
    encapsulated = False
    if struct.unpack_from("!H", frame, u + 2)[0] == GTPU_PORT:
        inner = _skip_gtpu(frame, u_end, u + 8)
        if inner is None:
            return None
        r = _ipv4_udp(frame, u_end, inner)
        if r is None:
            return None
        u, u_end = r
        encapsulated = True
    p = u + 8
    if p + PROBE_HEADER_BYTES > u_end:
        return None
    magic, version, qfi_hint, _rsv, run_tag, probe_id = struct.unpack_from(
        "!IBBHII", frame, p)
    if magic != PROBE_MAGIC or version != PROBE_VERSION:
        return None
    return Probe(run_tag, probe_id, qfi_hint, encapsulated)


# --------------------------------------------------------------------------
# pcap / pcapng readers -> (timestamp_ns, frame_bytes)
# --------------------------------------------------------------------------

LINKTYPE_ETHERNET = 1


def read_packets(path):
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 24:
        raise ValueError(f"{path}: too short for a capture file")
    magic = data[:4]
    if magic == b"\x0a\x0d\x0d\x0a":
        yield from _read_pcapng(data, path)
    else:
        yield from _read_pcap(data, path)


def _read_pcap(data, path):
    m = struct.unpack("<I", data[:4])[0]
    table = {
        0xA1B2C3D4: ("<", 1000), 0xA1B23C4D: ("<", 1),
        0xD4C3B2A1: (">", 1000), 0x4D3CB2A1: (">", 1),
    }
    if m not in table:
        raise ValueError(f"{path}: not a pcap/pcapng file")
    end, frac_to_ns = table[m]
    linktype = struct.unpack_from(end + "I", data, 20)[0] & 0x0FFFFFFF
    if linktype != LINKTYPE_ETHERNET:
        raise ValueError(f"{path}: linktype {linktype} is not Ethernet")
    off = 24
    while off + 16 <= len(data):
        sec, frac, caplen, _orig = struct.unpack_from(end + "IIII", data, off)
        off += 16
        yield sec * 1_000_000_000 + frac * frac_to_ns, data[off:off + caplen]
        off += caplen


def _tsresol_to_ns(code):
    """Return (numerator, denominator): ns = ts * num // den."""
    if code & 0x80:
        return 1_000_000_000, 1 << (code & 0x7F)
    exp = code
    if exp <= 9:
        return 10 ** (9 - exp), 1
    return 1, 10 ** (exp - 9)


def _read_pcapng(data, path):
    off = 0
    end = "<"
    interfaces = []
    while off + 12 <= len(data):
        btype = struct.unpack_from(end + "I", data, off)[0]
        if btype == 0x0A0D0D0A:  # Section Header Block
            bom = data[off + 8:off + 12]
            end = "<" if bom == b"\x4d\x3c\x2b\x1a" else ">"
            interfaces = []
        blen = struct.unpack_from(end + "I", data, off + 4)[0]
        if blen < 12 or off + blen > len(data):
            raise ValueError(f"{path}: corrupt pcapng block at {off}")
        body = data[off + 8:off + blen - 4]
        if btype == 1:  # Interface Description Block
            linktype = struct.unpack_from(end + "H", body, 0)[0]
            resol = (1000, 1)  # default 10^-6 s
            p = 8
            while p + 4 <= len(body):
                code, olen = struct.unpack_from(end + "HH", body, p)
                p += 4
                if code == 0:
                    break
                if code == 9 and olen >= 1:
                    resol = _tsresol_to_ns(body[p])
                p += (olen + 3) & ~3
            interfaces.append((linktype, resol))
        elif btype == 6:  # Enhanced Packet Block
            if_id, ts_hi, ts_lo, caplen, _orig = struct.unpack_from(
                end + "IIIII", body, 0)
            linktype, (num, den) = interfaces[if_id]
            if linktype != LINKTYPE_ETHERNET:
                raise ValueError(f"{path}: interface {if_id} is not Ethernet")
            ts = (ts_hi << 32) | ts_lo
            yield ts * num // den, body[20:20 + caplen]
        off += blen


# --------------------------------------------------------------------------
# TasQueue trace dump
# --------------------------------------------------------------------------

HEADER_FMT = "<8sII" + "Q" * 8 + "qQ" + "II" + "Q" + "QQ"
RECORD_FMT = "<QQIIIIIHBbBBBBI"
HEADER_FIELDS = ("magic version record_bytes capacity recorded overflow "
                 "untagged_skipped start_realtime_ns stop_realtime_ns "
                 "dump_realtime_ns hyperperiod_ns phase_offset_ns slot_ns "
                 "mode_at_dump trace_untagged unwritten").split()
RECORD_FIELDS = ("q_ns r_ns probe_id run_tag q_phase_ns r_phase_ns "
                 "schedule_generation wire_len class_value class_index event "
                 "mode flags burst_pos").split()
assert struct.calcsize(HEADER_FMT) == 128
assert struct.calcsize(RECORD_FMT) == 48


def read_trace(path):
    """Return (header dict, list of record dicts)."""
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 128:
        raise ValueError(f"{path}: shorter than the trace header")
    values = struct.unpack_from(HEADER_FMT, data, 0)
    header = dict(zip(HEADER_FIELDS, values[:len(HEADER_FIELDS)]))
    if header["magic"] != b"TASTRC01":
        raise ValueError(f"{path}: bad trace magic {header['magic']!r}")
    if header["version"] != 1 or header["record_bytes"] != 48:
        raise ValueError(f"{path}: unsupported trace version/record size")
    header["magic"] = header["magic"].decode()
    expected = 128 + 48 * header["recorded"]
    if len(data) != expected:
        raise ValueError(f"{path}: {len(data)} bytes, header implies {expected}")
    records = []
    for i in range(header["recorded"]):
        vals = struct.unpack_from(RECORD_FMT, data, 128 + 48 * i)
        rec = dict(zip(RECORD_FIELDS, vals[:len(RECORD_FIELDS)]))
        rec["index"] = i
        records.append(rec)
    return header, records


def phase_ns(t_ns, hyperperiod_ns, phase_offset_ns):
    """Same arithmetic as TasQueue::PhaseNs."""
    return (t_ns + phase_offset_ns) % hyperperiod_ns
