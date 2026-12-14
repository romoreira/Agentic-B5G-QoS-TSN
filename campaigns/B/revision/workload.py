#!/usr/bin/env python3
"""TRex workload for one run (node-ue). Usage: workload.py SPEC.json

SPEC keys
  name, run_tag, meta_out, topology            required
  server                                       default 127.0.0.1
  probes: [{session, pps, total, phase_streams, frame_bytes|payload_bytes}]
  background: {model: cbr|poisson|onoff, sessions: [..], mbps_total,
               frame_bytes, on_ms, off_ms, poisson_sources, seed}
  duration_s                                   background duration
  sync: {sessions: [..], pps, total, cycle_us, arrival_phase_us: {sid: us},
         start_latency_us, substreams, pdv: {dist: none|uniform|normal|exponential, ...}, seed}
        Synchronized talker as M sub-streams per session (see sync_streams);
        started on a CLOCK_REALTIME (PTP) cycle boundary. The realised
        arrival phase is measured at TasQueue (q_i); nothing assumes it.

Probe IDs: trex_probe.py layout. Background: inner UDP dport 9001 (not a
probe; TasQueue counts it as untagged). The TX capture keeps probes only.
"""

import importlib.util
import json
import math
import os
import random
import shlex
import struct
import sys
import time
from pathlib import Path

import trex.stl as stl
import trex.stl.api as api
from trex.stl.api import (STLClient, STLStream, STLPktBuilder, STLTXCont,
                          STLTXMultiBurst)

REPO = Path(__file__).resolve().parents[3]
sys.modules["trex_stl_lib"] = stl
sys.modules["trex_stl_lib.api"] = api
_spec = importlib.util.spec_from_file_location(
    "trex_probe", REPO / "pfcpsim-trex-lab/trex_probe.py")
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

PROBE_BPF = "udp dst port 2152 and udp[38:2] = 9000"


def topology(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            w = shlex.split(v)
            if len(w) == 1:
                out[k] = w[0]
    return out


def probe_streams(spec):
    streams, plan = [], []
    for p in spec.get("probes", []):
        sid = int(p["session"])
        pkt, off = probe.build_probe_packet(sid, spec["run_tag"],
                                            p.get("payload_bytes"),
                                            p.get("frame_bytes"))
        for st in probe.stream_plan([sid], int(p["total"]),
                                    int(p.get("phase_streams", 1)),
                                    float(p["pps"]), float(p.get("cycle_us", 1000))):
            vm = api.STLScVmRaw([
                api.STLVmFlowVar(name="probe_id", min_value=st["probe_id_base"],
                                 max_value=st["probe_id_base"] + probe.ID_STREAM_RANGE - 1,
                                 size=4, op="inc", step=1),
                api.STLVmWrFlowVar(fv_name="probe_id", pkt_offset=off),
            ])
            streams.append(STLStream(
                name=f"probe_s{sid}_p{st['phase']}",
                packet=STLPktBuilder(pkt=pkt, vm=vm),
                mode=api.STLTXSingleBurst(total_pkts=st["count"], pps=st["pps"]),
                isg=st["isg_us"]))
            st["frame_bytes"] = len(bytes(pkt))
            plan.append(st)
    return streams, plan


def background_streams(bg, duration_s):
    if not bg or float(bg.get("mbps_total", 0)) <= 0:
        return [], None
    rng = random.Random(int(bg.get("seed", 0)))
    sessions = [int(s) for s in bg["sessions"]]
    fb = int(bg.get("frame_bytes", 512))
    pps_each = float(bg["mbps_total"]) * 1e6 / (fb * 8) / len(sessions)
    model = bg.get("model", "cbr")
    streams, detail = [], {"model": model, "frame_bytes": fb, "sessions": sessions,
                           "pps_per_session": pps_each,
                           "rate_basis": "L2 frame bits without FCS"}
    for sid in sessions:
        pkt = STLPktBuilder(pkt=probe.build_background_packet(sid, fb))
        if model == "cbr":
            streams.append(STLStream(name=f"bg_s{sid}", packet=pkt,
                                     mode=STLTXCont(pps=pps_each),
                                     isg=rng.uniform(0, 1e6 / pps_each)))
        elif model == "poisson":
            n = int(bg.get("poisson_sources", 64))
            per = pps_each / n
            for j in range(n):
                streams.append(STLStream(name=f"bg_s{sid}_{j}", packet=pkt,
                                         mode=STLTXCont(pps=per),
                                         isg=rng.uniform(0, 1e6 / per)))
        elif model == "onoff":
            on, off = float(bg.get("on_ms", 20)), float(bg.get("off_ms", 20))
            on_pps = pps_each * (on + off) / on
            burst = max(1, round(on_pps * on / 1000))
            count = int(math.ceil(duration_s * 1000 / (on + off))) + 2
            streams.append(STLStream(
                name=f"bg_s{sid}", packet=pkt,
                mode=STLTXMultiBurst(pps=on_pps, pkts_per_burst=burst,
                                     count=count, ibg=off * 1000),
                isg=rng.uniform(0, (on + off) * 1000)))
            detail.update(on_ms=on, off_ms=off, on_pps=on_pps,
                          pkts_per_burst=burst)
        else:
            raise ValueError(f"unknown background model {model}")
    return streams, detail


def pdv_sampler(pdv, rng):
    dist = (pdv or {}).get("dist", "none")
    if dist == "none":
        return lambda: 0.0
    if dist == "uniform":
        a, b = float(pdv["a_us"]), float(pdv["b_us"])
        return lambda: rng.uniform(a, b)
    if dist == "normal":  # truncated at 0
        mu, sd = float(pdv.get("mean_us", 0)), float(pdv["sigma_us"])
        return lambda: max(0.0, rng.gauss(mu, sd))
    if dist == "exponential":
        m = float(pdv["mean_us"])
        return lambda: rng.expovariate(1.0 / m)
    raise ValueError(f"unknown pdv dist {dist}")


def sync_streams(spec):
    """Synchronized talker as ordinary TRex streams (no pcap replay: TRex push
    mode does not honour sub-millisecond gaps on the wire).

    Each session is split into M sub-streams; sub-stream j sends every M
    periods, starting at isg_j, and carries one PDV draw d_j from the declared
    distribution (M draws per session and run). Target arrival phase at the
    UPF of a packet of sub-stream j: arrival_phase(s) - pdv_mean + d_j.
    The run starts on a cycle boundary of CLOCK_REALTIME (wait_for_phase);
    start_latency_us is the calibrated delay from that call to the arrival
    at TasQueue, measured on q_i (UPF clock), not on TRex TX timestamps.
    """
    sy = spec["sync"]
    rng = random.Random(int(sy.get("seed", 0)))
    draw = pdv_sampler(sy.get("pdv"), rng)
    pdv_mean = float((sy.get("pdv") or {}).get("mean_us", 0)) if (sy.get("pdv") or {}).get("dist", "none") != "none" else 0.0
    cycle = float(sy.get("cycle_us", 1000))
    pps = float(sy["pps"])
    period = 1e6 / pps
    total = int(sy["total"])
    m = int(sy.get("substreams", 50))
    if m > probe.MAX_PHASE_STREAMS or total % m:
        raise ValueError("substreams must be <= 64 and divide total")
    lat = float(sy.get("start_latency_us", 0))
    phases = {int(k): float(v) for k, v in sy["arrival_phase_us"].items()}
    streams, plan = [], []
    for sid in [int(x) for x in sy["sessions"]]:
        pkt, off = probe.build_probe_packet(sid, spec["run_tag"], sy.get("payload_bytes"),
                                            sy.get("frame_bytes"))
        for j in range(m):
            d = draw()
            target = phases[sid] - pdv_mean + d
            x = (target - lat - j * period) % cycle
            isg = j * period + x
            base = probe.probe_id_base(sid, j)
            vm = api.STLScVmRaw([
                api.STLVmFlowVar(name="probe_id", min_value=base,
                                 max_value=base + probe.ID_STREAM_RANGE - 1, size=4, op="inc", step=1),
                api.STLVmWrFlowVar(fv_name="probe_id", pkt_offset=off),
            ])
            streams.append(STLStream(name=f"sync_s{sid}_j{j}", packet=STLPktBuilder(pkt=pkt, vm=vm),
                                     mode=api.STLTXSingleBurst(total_pkts=total // m, pps=pps / m),
                                     isg=isg))
            plan.append({"session": sid, "phase": j, "probe_id_base": base, "count": total // m,
                         "pps": pps / m, "isg_us": isg, "pdv_us": d, "arrival_phase_us": target % cycle,
                         "nominal_arrival_phase_us": phases[sid], "sub_period_us": m * period,
                         "frame_bytes": len(bytes(pkt))})
    return streams, plan


def wait_for_phase(cycle_us, call_phase_us):
    """Busy-wait on CLOCK_REALTIME until now mod cycle == call_phase."""
    cyc = int(cycle_us * 1000)
    target = int(call_phase_us * 1000) % cyc
    now = time.time_ns()
    t_call = now - now % cyc + target
    while t_call < now + 20_000_000:  # at least 20 ms ahead
        t_call += cyc
    while time.time_ns() < t_call - 2_000_000:
        time.sleep(0.0005)
    while time.time_ns() < t_call:
        pass
    return t_call


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    topo = topology(spec["topology"])
    probe.UE_N3_MAC = topo["UE_N3_MAC"]
    probe.UPF_N3_MAC = topo["UPF_N3_MAC"]
    name = spec["name"]
    duration = float(spec.get("duration_s", 0))

    meta = {"name": name, "run_tag": spec["run_tag"], "spec": spec,
            "id_session_shift": probe.ID_SESSION_SHIFT,
            "server_capture": f"tmp/{name}.pcapng"}
    sync = bool(spec.get("sync"))
    if sync:
        streams, plan = sync_streams(spec)
    else:
        streams, plan = probe_streams(spec)
    bg, bg_detail = background_streams(spec.get("background"), duration)
    bg_detail = [bg_detail] if bg_detail else []
    for extra in spec.get("extra_background", []):
        s2, d2 = background_streams(extra, duration)
        bg += s2
        if d2:
            bg_detail.append(d2)
    if sync and bg:
        raise ValueError("sync talker cannot be combined with background streams")
    meta["streams"] = plan
    meta["background"] = bg_detail
    n_probes = sum(p["count"] for p in plan)

    client = STLClient(server=spec.get("server", "127.0.0.1"))
    client.connect()
    cap = None
    try:
        client.reset(ports=[0])
        client.set_service_mode(ports=[0])
        cap = client.start_capture(tx_ports=[0], rx_ports=[], limit=3 * n_probes + 1000,
                                   mode="fixed", endpoint=f"file:///tmp/{name}.pcapng",
                                   bpf_filter=PROBE_BPF)
        client.clear_stats(ports=[0])
        if sync:
            sy = spec["sync"]
            client.add_streams(streams, ports=[0])
            t_call = wait_for_phase(float(sy.get("cycle_us", 1000)), 0.0)
            client.start(ports=[0], force=True)
            meta["sync_call_realtime_ns"] = t_call
            meta["tx_start_realtime_ns"] = time.time_ns()
            client.wait_on_traffic(ports=[0])
        else:
            if streams:
                client.add_streams(streams, ports=[0])
            if bg:
                client.add_streams(bg, ports=[0])
            meta["tx_start_realtime_ns"] = time.time_ns()
            if bg:
                client.start(ports=[0], force=True, duration=duration)
            else:
                client.start(ports=[0], force=True)
            client.wait_on_traffic(ports=[0])
        meta["tx_end_realtime_ns"] = time.time_ns()
        time.sleep(1)
        client.stop_capture(cap["id"])
        cap = None
        st = client.get_stats(ports=[0]).get(0, {})
        meta["trex_port0"] = {k: st.get(k) for k in
                              ("opackets", "obytes", "oerrors", "ipackets")}
        meta["probes_planned"] = n_probes
        meta["background_packets_sent"] = (int(st.get("opackets", 0)) - n_probes
                                           if bg else 0)
    finally:
        if cap is not None:
            client.stop_capture(cap["id"])
        client.disconnect()
    Path(spec["meta_out"]).write_text(json.dumps(meta, indent=2, default=str) + "\n")
    print(json.dumps({"ok": True, "probes": n_probes,
                      "background_sent": meta["background_packets_sent"]}))


if __name__ == "__main__":
    main()
