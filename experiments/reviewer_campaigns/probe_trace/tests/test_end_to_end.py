#!/usr/bin/env python3
"""Offline end-to-end test of the probe-ID chain (no TRex, no BESS needed).

1. Builds probe frames with the real pfcpsim-trex-lab/trex_probe.py and
   emulates the TRex field engine writing probe_id at the reported offset.
2. Checks header checksums and parses the frames with the C++ parser
   (tas_probe.h) and the Python parser; both must agree, encapsulated
   (N3) and decapsulated (N6), with and without a GTP-U PSC extension.
3. Writes a trace with the real C++ record layout, synthetic TX pcapng and
   RX pcap, runs join_probe_trace.py, and expects PASS; then injects faults
   (lost RX, overflow, duplicate TX, dropped probe seen at RX) and expects
   FAIL with the right check.

Usage: python3 tests/test_end_to_end.py   (needs g++ and scapy)
"""

import json
import struct
import subprocess
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
PT = HERE.parent
REPO = PT.parents[2]
MODULES = REPO / "upf/bess-custom/core/modules"
sys.path.insert(0, str(PT))
import probe_trace_lib as lib  # noqa: E402

from scapy.all import Ether, IP, UDP, Raw  # noqa: E402


# ---- stub TRex API so the real profile module imports -----------------------
class _Rec:
    def __init__(self, *a, **k):
        self.args, self.kw = a, k


stub = types.ModuleType("trex_stl_lib.api")
for name in ("STLStream", "STLPktBuilder", "STLTXSingleBurst", "STLScVmRaw",
             "STLVmFlowVar", "STLVmWrFlowVar"):
    setattr(stub, name, type(name, (_Rec,), {}))
stub.__all__ = [n for n in dir(stub) if n.startswith("STL")]
sys.modules["trex_stl_lib"] = types.ModuleType("trex_stl_lib")
sys.modules["trex_stl_lib.api"] = stub
sys.path.insert(0, str(REPO / "pfcpsim-trex-lab"))
import trex_probe  # noqa: E402

RUN_TAG = 0x5A17C0DE
TOTAL = 200
PPS = 1000.0
PHASE_STREAMS = 4
T0 = 1_765_400_000_000_000_000  # arbitrary CLOCK_REALTIME origin (ns)
WINDOWS = {1: (0, 333_000), 2: (333_000, 666_000), 3: (666_000, 1_000_000)}


def fail(msg):
    print("TEST FAILURE:", msg)
    sys.exit(1)


def emulate_field_engine():
    """Return list of (sid, n, frame_bytes) as TRex would transmit them."""
    streams = trex_probe.register().get_streams(
        ["--session", "all", "--pps", str(PPS), "--total", str(TOTAL),
         "--run-tag", hex(RUN_TAG), "--phase-streams", str(PHASE_STREAMS)])
    if len(streams) != 3 * PHASE_STREAMS:
        fail("wrong number of TRex streams")
    out = []
    for st in streams:
        sid = int(st.kw["name"].split("session")[1][0])
        phase = int(st.kw["name"].split("_phase")[1])
        vm = st.kw["packet"].kw["vm"].args[0]
        var, wr = vm[0].kw, vm[1].kw
        assert var["op"] == "inc" and var["size"] == 4
        assert var["min_value"] == (sid << trex_probe.ID_SESSION_SHIFT) | (phase << 20)
        assert abs(st.kw["isg"] - phase * 1000.0 / PHASE_STREAMS) < 1e-9
        assert st.kw["mode"].kw["total_pkts"] == TOTAL // PHASE_STREAMS
        template = bytearray(bytes(st.kw["packet"].kw["pkt"]))
        legacy = bytes(trex_probe_legacy_frame(sid))
        if len(template) != len(legacy):
            fail(f"frame size {len(template)} != legacy {len(legacy)} (sid {sid})")
        for k in range(TOTAL // PHASE_STREAMS):
            f = bytearray(template)
            struct.pack_into("!I", f, wr["pkt_offset"], var["min_value"] + k)
            n = phase * (TOTAL // PHASE_STREAMS) + k  # per-session index
            out.append((sid, n, bytes(f), var["min_value"] + k))
    return out


def trex_probe_legacy_frame(sid):
    """Frame built exactly like trex_tas.py (for size parity)."""
    cfg = trex_probe.SESSIONS[sid]
    payload = (f"TAS-UPF:SESSION={sid}:BASEID={cfg['base_id']}:"
               f"TEID={cfg['ul_teid']}:QFI={cfg['qfi']}").encode()
    inner = bytes(IP(src=cfg["inner_src"], dst=trex_probe.INNER_DST)
                  / UDP(sport=12000 + sid, dport=9000) / Raw(payload))
    gtpu = struct.pack("!BBHI", 0x30, 0xFF, len(inner), cfg["ul_teid"])
    return (Ether(src=trex_probe.UE_N3_MAC, dst=trex_probe.UPF_N3_MAC)
            / IP(src="10.10.10.2", dst="10.10.10.1")
            / UDP(sport=2152, dport=2152) / Raw(gtpu + inner))


def decap(frame):
    """N6 form: Ethernet + inner IPv4 packet (what GtpuDecap leaves)."""
    eth = Ether(frame)
    inner = bytes(eth[Raw].load)[8:]
    return bytes(Ether(src="10:70:fd:e5:ab:d9", dst="10:70:fd:e5:b2:69", type=0x0800)) + inner


def with_psc(frame, qfi):
    """Same probe with a GTP-U PDU Session Container extension header."""
    eth = Ether(frame)
    inner = bytes(eth[Raw].load)[8:]
    teid = struct.unpack("!I", bytes(eth[Raw].load)[4:8])[0]
    ext = bytes([0, 0, 0x85]) + bytes([1, 0x10, qfi, 0])
    gtpu = struct.pack("!BBHI", 0x34, 0xFF, len(inner) + 4 + 4, teid)
    gtpu += b"\x00" + ext
    return bytes(Ether(src=eth.src, dst=eth.dst) / IP(src="10.10.10.2", dst="10.10.10.1")
                 / UDP(sport=2152, dport=2152, chksum=0) / Raw(gtpu + inner))


def check_checksums(frame):
    e = Ether(frame)
    ip_o = e[IP]
    if ip_o[UDP].chksum != 0:
        fail("outer UDP checksum must be 0")
    stored = ip_o.chksum
    ip_o.chksum = None
    if IP(bytes(ip_o)).chksum != stored:
        fail("outer IPv4 checksum invalid")
    inner = IP(bytes(e[Raw].load)[8:])
    if inner[UDP].chksum != 0:
        fail("inner UDP checksum must be 0")
    stored = inner.chksum
    inner.chksum = None
    if IP(bytes(inner)).chksum != stored:
        fail("inner IPv4 checksum invalid")


def build_writer(tmp):
    exe = tmp / "trace_writer"
    subprocess.run(["g++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror",
                    "-Wshadow", "-Wcast-align", "-I", str(MODULES),
                    str(HERE / "trace_writer.cc"), "-o", str(exe)], check=True)
    return exe


def run_writer(exe, lines, out, overflow=0):
    res = subprocess.run([str(exe), str(out), str(overflow)], input="\n".join(lines) + "\n",
                         capture_output=True, text=True, check=True)
    return res.stdout.split("\n")[:-1]


def write_pcapng(path, pkts):
    def block(btype, body):
        pad = (-len(body)) % 4
        n = 12 + len(body) + pad
        return struct.pack("<II", btype, n) + body + b"\0" * pad + struct.pack("<I", n)
    shb = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
    opts = struct.pack("<HHB3x", 9, 1, 9) + struct.pack("<HH", 0, 0)
    idb = block(1, struct.pack("<HHI", 1, 0, 65535) + opts)
    data = shb + idb
    for ts, f in pkts:
        body = struct.pack("<IIIII", 0, ts >> 32, ts & 0xFFFFFFFF, len(f), len(f)) + f
        data += block(6, body)
    path.write_bytes(data)


def write_pcap_nano(path, pkts):
    data = struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 1)
    for ts, f in pkts:
        data += struct.pack("<IIII", ts // 10**9, ts % 10**9, len(f), len(f)) + f
    path.write_bytes(data)


def scenario(tmp, exe, frames, name, overflow=0, lose_rx=0, dup_tx=False,
             leak_drop=False):
    d = tmp / name
    d.mkdir()
    lines, tx, rx = [], [], []
    drop_ids = []
    for i, (sid, n, f, pid) in enumerate(frames):
        t = T0 + int(n * 1e9 / PPS) + sid * 7_000
        q = t + 40_000
        w0, w1 = WINDOWS[sid]
        r = q + ((w0 + 5_000 - lib.phase_ns(q, 1_000_000, 0)) % 1_000_000)
        drop = n % 25 == 7
        tx.append((t, f))
        if drop:
            lines.append(f"{decap(f).hex()} 5 {q} 0 {q % 1_000_000} 0 {sid}")
            drop_ids.append(pid)
        else:
            lines.append(f"{decap(f).hex()} 1 {q} {r} {q % 1_000_000} {r % 1_000_000} {sid}")
            rx.append((r + 23_000, decap(f)))
        if dup_tx and i == 3:
            tx.append((t + 1, f))
    if leak_drop:
        f = next(fr for _s, _n, fr, p in frames if p == drop_ids[0])
        rx.append((T0 + 5, decap(f)))
    rx = rx[lose_rx:]
    out = run_writer(exe, lines, d / "trace.bin", overflow)
    if any(not o.startswith("ok") for o in out):
        fail(f"C++ parser rejected a decapsulated probe in {name}")
    write_pcapng(d / "tx.pcapng", tx)
    write_pcap_nano(d / "rx.pcap", rx)
    meta = {"run_tag": RUN_TAG, "total_per_session": TOTAL, "id_session_shift": trex_probe.ID_SESSION_SHIFT,
            "sessions": {str(s): {"probe_id_base": s << trex_probe.ID_SESSION_SHIFT} for s in (1, 2, 3)},
            "streams": trex_probe.stream_plan([1, 2, 3], TOTAL, PHASE_STREAMS, PPS)}
    (d / "meta.json").write_text(json.dumps(meta))
    snap = {"get_schedule": {"classes": [
        {"qfi": q, "window_start_ns": a, "window_end_ns": b} for q, (a, b) in WINDOWS.items()]}}
    (d / "snapshot.json").write_text(json.dumps(snap))
    res = subprocess.run([sys.executable, str(PT / "join_probe_trace.py"),
                          "--tx", str(d / "tx.pcapng"), "--rx", str(d / "rx.pcap"),
                          "--trace", str(d / "trace.bin"), "--meta", str(d / "meta.json"),
                          "--snapshot", str(d / "snapshot.json"), "--out", str(d / "out")],
                         capture_output=True, text=True)
    report = json.loads((d / "out/validation.json").read_text())
    return res.returncode, report, d


def main():
    frames = emulate_field_engine()
    if len(frames) != 3 * TOTAL:
        fail("wrong frame count")
    for _, _, f, _ in frames[:5] + frames[-5:]:
        check_checksums(f)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        exe = build_writer(tmp)

        # Parser agreement: C++ vs Python on N3, N6 and PSC forms + negatives.
        samples = []
        for sid, n, f, _ in frames[::37]:
            samples += [f, decap(f), with_psc(f, sid)]
        bad = bytearray(frames[0][2])
        bad[bad.find(b"TSNP")] ^= 0xFF  # corrupt magic
        frag = bytearray(decap(frames[1][2]))
        frag[14 + 6] |= 0x20  # IPv4 MF flag
        negatives = [bytes(bad), bytes(frag), b"\x00" * 60]
        out = run_writer(exe, [f"{s.hex()} 255 0 0 0 0 0" for s in samples + negatives],
                         tmp / "parse_only.bin")
        for s, o in zip(samples + negatives, out):
            p = lib.parse_probe(s)
            cpp = None if o == "noprobe" else tuple(int(x) for x in o.split()[1:])
            py = None if p is None else (p.run_tag, p.probe_id, int(p.encapsulated))
            if cpp != py:
                fail(f"parser mismatch C++={cpp} Python={py}")
        if any(o != "noprobe" for o in out[len(samples):]):
            fail("negative frames were accepted")
        if any(o == "noprobe" for o in out[:len(samples)]):
            fail("valid frames were rejected")
        print(f"parser agreement: {len(samples)} valid + {len(negatives)} negative frames OK")

        rc, rep, d = scenario(tmp, exe, frames, "clean")
        if rc != 0 or not rep["pass"]:
            fail(f"clean scenario should pass: {rep['checks']}")
        rows = (d / "out/packets.csv").read_text().splitlines()
        if len(rows) != 1 + 3 * TOTAL:
            fail("packets.csv row count")
        print("clean:", rep["trace"]["events"], "hold p50 =",
              rep["timing_ns"]["hold"]["p50"], "release_to_rx p50 =",
              rep["timing_ns"]["release_to_rx"]["p50"])

        for name, kw, check in [
            ("lost_rx", {"lose_rx": 1}, "rx_equals_forwarded"),
            ("overflow", {"overflow": 3}, "trace_no_overflow"),
            ("dup_tx", {"dup_tx": True}, "no_duplicates"),
            ("drop_leak", {"leak_drop": True}, "no_dropped_probe_at_rx"),
        ]:
            rc, rep, _ = scenario(tmp, exe, frames, name, **kw)
            if rc == 0 or rep["checks"][check]:
                fail(f"{name}: expected {check} to FAIL")
            print(f"{name}: correctly FAIL on {check}")
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
