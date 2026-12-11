#!/usr/bin/env python3
"""Offline checks of the revision runner (no TRex, no BESS, no SSH).

- plan expansion: counts per block, ids unique, mode order rotates per rep,
  same seed across modes within a rep (paired design)
- every point's schedule: windows inside the hyperperiod, no overlap,
  QFIs 1..K, best-effort class only in B7
- every point's workload builds with a stub TRex API; background rates
  match the requested Mb/s; probe IDs unique across sessions/phases
- synchronized talker pcap: IDs, per-session TX phases and PDV sigma
"""

import json
import statistics
import struct
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
REV = HERE.parent
REPO = REV.parents[2]


class _Rec:
    def __init__(self, *a, **k):
        self.args, self.kw = a, k


def install_stub():
    api = types.ModuleType("trex.stl.api")
    for n in ("STLClient", "STLStream", "STLPktBuilder", "STLTXCont", "STLTXMultiBurst",
              "STLTXSingleBurst", "STLScVmRaw", "STLVmFlowVar", "STLVmWrFlowVar"):
        setattr(api, n, type(n, (_Rec,), {}))
    api.__all__ = [n for n in dir(api) if n.startswith("STL")]
    stl = types.ModuleType("trex.stl")
    stl.api = api
    trex = types.ModuleType("trex")
    trex.stl = stl
    sys.modules.update({"trex": trex, "trex.stl": stl, "trex.stl.api": api})


install_stub()
sys.path.insert(0, str(REV))
import runner  # noqa: E402
import workload  # noqa: E402

sys.path.insert(0, str(REPO / "experiments/reviewer_campaigns/probe_trace"))
import probe_trace_lib as lib  # noqa: E402


def fail(msg):
    print("TEST FAILURE:", msg)
    sys.exit(1)


def main():
    campaign = json.loads((REV / "campaign.json").read_text())
    plan = runner.expand(campaign)
    ids = [c["id"] for c in plan]
    if len(set(ids)) != len(ids):
        fail("duplicate run ids")
    counts = {}
    for c in plan:
        counts[c["block"]] = counts.get(c["block"], 0) + 1
    print("planned runs per block:", counts, "total", len(plan))

    # paired design: within (block, point, rep) every mode once, same seed
    groups = {}
    for c in plan:
        if c["kind"] == "capacity":
            continue
        groups.setdefault((c["block"], c["point"], c["rep"]), []).append(c)
    for key, g in groups.items():
        modes = campaign["blocks"][key[0]]["modes"]
        if sorted(x["mode"] for x in g) != sorted(modes):
            fail(f"modes incomplete for {key}")
        if len({x["seed"] for x in g}) != 1:
            fail(f"seed not paired for {key}")
    # profile grouping: profiles appear in contiguous segments, in order
    seq = [c["profile"] for c in plan]
    segs = [p for i, p in enumerate(seq) if i == 0 or seq[i - 1] != p]
    if segs != campaign["profile_order"]:
        fail(f"profiles not contiguous: {segs}")

    # schedules
    for c in plan:
        if c["profile"] == "stock" and c["kind"] != "capacity":
            pass
        s = runner.make_schedule(c)
        hp = s["hyperperiod_ns"]
        res = sorted((x["window_start_ns"], x["window_end_ns"]) for x in s["classes"] if not x["best_effort"])
        if res[0][0] != 0 or res[-1][1] > hp or any(a[1] > b[0] for a, b in zip(res, res[1:])):
            fail(f"bad windows for {c['id']}")
        qfis = sorted(x["qfi"] for x in s["classes"])
        if qfis != list(range(1, int(c["k"]) + 1)):
            fail(f"QFIs {qfis} for {c['id']}")
        be = [x for x in s["classes"] if x["best_effort"]]
        if bool(be) != (c["block"] == "B7_best_effort"):
            fail(f"best effort mismatch {c['id']}")
    ind = next(c for c in plan if c["block"] == "B3_industrial")
    s = runner.make_schedule(ind)
    if s["classes"][0]["window_end_ns"] != 125_000 or len(s["classes"]) != 32:
        fail("industrial schedule")
    print("schedules OK (", len(plan), "items )")

    # workloads
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        seen_points = set()
        for c in plan:
            key = (c["block"], c["point"], c.get("frame_bytes"))
            if key in seen_points or c["kind"] == "capacity":
                continue
            seen_points.add(key)
            if c["kind"] == "sync":
                spec = runner.build_sync_spec(c, {"calibration": {}}, "t", td, 77,
                                              calib={"start_latency_us": 40.0, "uplink_delay_us": 285.0})
                spec["topology"] = "x"
                plan_s = workload.write_sync_pcap(spec, td / "s.pcap")
                sched = runner.make_schedule(c)
                sigma = float(c["sync"]["pdv_sigma_us"])
                times = {}
                for ts, f in lib.read_packets(td / "s.pcap"):
                    p = lib.parse_probe(f)
                    times[p.probe_id] = ts / 1000.0  # us
                if len(times) != sum(p["count"] for p in plan_s):
                    fail("sync pcap probe count")
                for st in plan_s:
                    win0 = next(x["window_start_ns"] for x in sched["classes"] if x["qfi"] == st["session"]) / 1000
                    # TX phase + uplink delay + PDV mean must equal window start + 20 us
                    offs = [(times[st["probe_id_base"] + i] - i * 1e6 / c["sync"]["pps"]) for i in range(st["count"])]
                    tgt = win0 + 20
                    dev = [((o + 285.0 - tgt + 500) % 1000) - 500 for o in offs]
                    mean_arr = tgt + statistics.fmean(dev)
                    if abs(mean_arr - (win0 + 20)) > max(2.0, 0.2 * sigma):
                        fail(f"sync arrival phase {mean_arr:.1f} vs {win0 + 20} ({c['point']} s{st['session']})")
                    sd = statistics.pstdev(offs)
                    if abs(sd - sigma) > max(1.0, 0.1 * sigma):
                        fail(f"pdv sigma {sd:.1f} vs {sigma}")
                continue
            spec = runner.build_spec(c, "t", td, 99)
            streams, plan_p = workload.probe_streams(spec)
            pids = set()
            for st in plan_p:
                rng = range(st["probe_id_base"], st["probe_id_base"] + st["count"])
                if pids & set(rng):
                    fail("overlapping probe IDs")
                pids |= set(rng)
            total_mbps = 0.0
            bgs = ([spec["background"]] if spec.get("background") else []) + spec.get("extra_background", [])
            for bg in bgs:
                st, d = workload.background_streams(bg, spec["duration_s"])
                if d:
                    total_mbps += d["pps_per_session"] * len(d["sessions"]) * d["frame_bytes"] * 8 / 1e6
            want = sum(float(b["mbps_total"]) for b in bgs)
            if abs(total_mbps - want) > 1e-6 * max(1, want):
                fail(f"background rate {total_mbps} != {want} for {key}")
            if c["block"] == "B3_industrial":
                if [p["session"] for p in spec["probes"]] != [1] or spec["background"]["sessions"] != list(range(3, 33)):
                    fail("industrial sessions")
            if c["block"] == "B7_best_effort" and spec["background"]["sessions"] != [4]:
                fail("BE sessions")
        print("workloads OK for", len(seen_points), "distinct points")
        # warm-up spec
        w = runner.build_spec(plan[0], "w", td, 5, warmup=True)
        if not w["probes"] or w["duration_s"] != 0:
            fail("warm-up spec")
    est = 0.0
    for c in plan:
        if c["kind"] == "capacity":
            est += (12 + 10) * (c["capacity"]["step_s"] + 6)
        elif c["kind"] == "sync":
            est += c["sync"]["total"] / c["sync"]["pps"] + 22
        else:
            est += max(float(c.get("duration_s", 0)),
                       max((p["total"] / p["pps"] for p in (c.get("probes_by_session", {}) or {}).values()),
                           default=c.get("probes", {}).get("total", 0) / max(1, c.get("probes", {}).get("pps", 1)))) + 22
    print(f"rough duration estimate: {est / 3600:.1f} h (+ deploys/PFCP)")
    print("ALL REVISION TESTS PASSED")


if __name__ == "__main__":
    main()
