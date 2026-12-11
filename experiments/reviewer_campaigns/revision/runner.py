#!/usr/bin/env python3
"""Revision campaign runner (node-ue). See README.md.

  runner.py preflight            -> dir with one short run per block (all profiles)
  runner.py plan    [--blocks B1_conformance,...] [--reps N]  -> new campaign dir
  runner.py run     DIR          execute / resume (use run_campaign.sh for nohup)
  runner.py status  DIR
  runner.py one     DIR RUN_ID   execute a single planned run (debug)

Each run directory is immutable once completed: spec, configs, UPF and NIC
counters before/after, trace, TX/RX captures, join outputs, summary.json.
"""

import argparse
import copy
import csv
import json
import os
import shlex
import shutil
import statistics
import subprocess
import sys
import time
import traceback
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
JOIN = REPO / "experiments/reviewer_campaigns/probe_trace/join_probe_trace.py"
START_SLICES = REPO / "experiments/reviewer_campaigns/paper_v4/start-slices-dynamic.sh"
UPF_CTL = HERE / "upf_ctl.py"
WORKLOAD = HERE / "workload.py"

ENV = {
    "ssh_key": os.environ.get("SSH_KEY", str(Path.home() / ".ssh/tas_upf_campaign")),
    "upf_host": os.environ.get("UPF_HOST", "ubuntu@10.30.30.1"),
    "upf_repo": os.environ.get("UPF_REPO", "Agentic-B5G-QoS-TSN"),
    "return_if": os.environ.get("RETURN_IF", "enp8s0np0"),
    "trex_python": os.environ.get(
        "TREX_PYTHON", "/opt/trex-current/automation/trex_control_plane/interactive"),
    "trex_scripts": os.environ.get("TREX_SCRIPTS", str(Path.home() / "trex-ptp-source/scripts")),
    "topology": os.environ.get("FABRIC_TOPOLOGY_CONFIG", str(REPO / "fabric-topology.env")),
    "rdma_lib": os.environ.get("RDMA_LIB", str(Path.home() / "rdma-core-v55.0/build/lib")),
    "trex_cfg": os.environ.get("TREX_CFG", "/etc/trex_cfg-n3-dummy.yaml"),
}
MODES_TAS = {"passthrough", "drain", "strict", "tas"}


# --------------------------------------------------------------------------- utils

def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def atomic_json(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, default=str) + "\n")
    os.replace(tmp, path)


def log(cdir, msg):
    line = f"[{now_iso()}] {msg}"
    print(line, flush=True)
    with open(Path(cdir) / "master.log", "a") as fh:
        fh.write(line + "\n")


def sh(cmd, timeout=600, check=True, input_text=None, env=None):
    p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True,
                       timeout=timeout, input=input_text,
                       env={**os.environ, **(env or {})})
    if check and p.returncode != 0:
        raise RuntimeError(f"command failed ({p.returncode}): {cmd}\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}")
    return p


def ssh(remote, timeout=600, check=True, input_text=None):
    cmd = ["ssh", "-i", ENV["ssh_key"], "-o", "BatchMode=yes", ENV["upf_host"], remote]
    return sh(cmd, timeout=timeout, check=check, input_text=input_text)


def upf_ctl(op, arg=None, timeout=120):
    remote = (f"sudo -n docker exec -i bess python3 - {shlex.quote(op)} "
              f"{shlex.quote(json.dumps(arg or {}))}")
    out = ssh(remote, timeout=timeout, input_text=UPF_CTL.read_text()).stdout
    for line in reversed(out.strip().splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise RuntimeError(f"upf_ctl {op}: no JSON in output: {out[-500:]}")


def ethtool_return():
    out = sh(["sudo", "-n", "ethtool", "-S", ENV["return_if"]]).stdout
    res = {}
    for line in out.splitlines():
        if ":" in line:
            k, _, v = line.strip().partition(":")
            try:
                res[k.strip()] = int(v.strip())
            except ValueError:
                pass
    return res


def deep_merge(a, b):
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# ------------------------------------------------------------------------- schedule

def weighted_slots(total, weights):
    raw = [total * w / sum(weights) for w in weights]
    slots = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: raw[i] - slots[i], reverse=True)[:total - sum(slots)]:
        slots[i] += 1
    if min(slots) < 1:
        raise ValueError("a class got zero slots; increase the hyperperiod")
    return slots


def make_schedule(cfg):
    k = int(cfg["k"])
    hp = int(cfg["hyperperiod_us"]) * 1000
    slot = int(cfg.get("slot_us", 1)) * 1000
    total = hp // slot
    sch = cfg.get("schedule", {"type": "equal"})
    t = sch.get("type", "equal")
    be_qfi = None
    if t == "equal":
        slots = weighted_slots(total, [1] * k)
    elif t == "first_window":
        first = int(sch["first_us"]) * 1000 // slot
        slots = [first] + weighted_slots(total - first, [1] * (k - 1))
    elif t == "best_effort":
        res = int(sch["reserved_us"]) * 1000 // slot
        slots = [res] * (k - 1)
        be_qfi = k
    else:
        raise ValueError(f"unknown schedule type {t}")
    classes, cursor = [], 0
    for i, n in enumerate(slots, start=1):
        classes.append({"class_id": i, "qfi": i, "enabled": True, "best_effort": False,
                        "window_start_ns": cursor * slot, "window_end_ns": (cursor + n) * slot,
                        "max_hold_ns": int(cfg["max_hold_us"]) * 1000, "priority": i - 1,
                        "queue_size": int(cfg["queue_size"])})
        cursor += n
    if be_qfi:
        classes.append({"class_id": be_qfi, "qfi": be_qfi, "enabled": True, "best_effort": True,
                        "window_start_ns": 0, "window_end_ns": 0,
                        "max_hold_ns": int(cfg["max_hold_us"]) * 1000, "priority": be_qfi - 1,
                        "queue_size": int(cfg["queue_size"])})
    return {"hyperperiod_ns": hp, "slot_ns": slot, "phase_offset_ns": 0,
            "late_policy": int(cfg.get("late_policy", 0)), "classes": classes}


# ----------------------------------------------------------------------------- plan

def expand(campaign, blocks=None, reps=None):
    reps = reps or int(campaign["repetitions"])
    items = []
    by_block = campaign["blocks"]
    order = campaign["profile_order"]
    for profile in order:
        for bname, b in by_block.items():
            if b["profile"] != profile or (blocks and bname not in blocks):
                continue
            for pt in b["points"]:
                if "ref" in pt:
                    rb, rl = pt["ref"].split("/")
                    src = next(p for p in by_block[rb]["points"] if p["label"] == rl)
                    pt = {**copy.deepcopy(src), "label": pt["label"]}
                cfg = deep_merge(deep_merge(campaign["defaults"], b.get("common", {})), pt)
                cfg["block"], cfg["profile"], cfg["point"] = bname, profile, pt["label"]
                if "capacity" in b:
                    for fb in b["capacity"]["frame_bytes"]:
                        for mode in b["modes"]:
                            c = deep_merge(cfg, {"mode": mode, "capacity": b["capacity"],
                                                 "frame_bytes": fb, "kind": "capacity"})
                            items.append(c)
                    continue
                for rep in range(1, reps + 1):
                    modes = list(b["modes"])
                    r = (rep - 1) % len(modes)
                    for mode in modes[r:] + modes[:r]:  # rotate order per rep
                        c = deep_merge(cfg, {"mode": mode, "rep": rep,
                                             "seed": int(campaign["base_seed"]) + 1000 * rep,
                                             "kind": "sync" if "sync" in cfg else "run"})
                        items.append(c)
    # minimise PFCP churn inside a profile: stable sort by (profile order, K, mbr)
    prof_idx = {p: i for i, p in enumerate(order)}
    items.sort(key=lambda c: (prof_idx[c["profile"]], int(c["k"]), int(c["mbr_kbps"])))
    for i, c in enumerate(items):
        tag = f"rep{c['rep']:02d}" if "rep" in c else f"{c['frame_bytes']}B"
        c["id"] = f"{i:04d}__{c['block']}__{c['point']}__{c['mode']}__{tag}"
    return items


PREFLIGHT_PICK = {
    "B1_conformance": [("E1", "tas")],
    "B2_operating_points": [("rho1.05", "tas"), ("K63", "tas"), ("size128", "tas"), ("rho0.5", "strict")],
    "B3_industrial": [("K32_rho1.05", "tas")],
    "B5_sync_pdv": [("sigma50", "tas")],
    "B7_best_effort": [("be500", "tas")],
    "B6_stock": [("E1", "stock"), ("K32_rho1.05", "stock")],
    "B7b_best_effort_nopol": [("be4000", "tas")],
}


def cmd_preflight(args):
    """One short run per block, through every deploy profile."""
    campaign = json.loads((HERE / "campaign.json").read_text())
    blocks = set(args.blocks.split(",")) if getattr(args, "blocks", None) else None
    items, picked = expand(campaign, blocks=blocks, reps=1), []
    for c in items:
        if c["kind"] == "capacity":
            if c["mode"] == "tas" and int(c["frame_bytes"]) == 512:
                c["capacity"] = {**c["capacity"], "step_s": 3, "trials": 1, "rates_mpps": [0.01, 0.5]}
                picked.append(c)
        elif (c["point"], c["mode"]) in PREFLIGHT_PICK.get(c["block"], []):
            picked.append(c)
    for i, c in enumerate(picked):
        c["id"] = f"pf{i:02d}__" + c["id"].split("__", 1)[1]
    cdir = REPO / "results/revision" / time.strftime("preflight_%Y%m%dT%H%M%SZ", time.gmtime())
    (cdir / "runs").mkdir(parents=True)
    shutil.copy(HERE / "campaign.json", cdir / "campaign.json")
    atomic_json(cdir / "plan.json", picked)
    atomic_json(cdir / "state.json", {"created": now_iso(), "planned": len(picked), "completed": [],
                                      "failed": {}, "current": None, "profile": None, "pfcp": None,
                                      "calibration": {}})
    print(cdir)
    for c in picked:
        print("  ", c["id"])


def cmd_plan(args):
    campaign = json.loads((HERE / "campaign.json").read_text())
    blocks = set(args.blocks.split(",")) if args.blocks else None
    items = expand(campaign, blocks, args.reps)
    cid = time.strftime("revision_%Y%m%dT%H%M%SZ", time.gmtime())
    cdir = REPO / "results/revision" / cid
    (cdir / "runs").mkdir(parents=True)
    shutil.copy(HERE / "campaign.json", cdir / "campaign.json")
    atomic_json(cdir / "plan.json", items)
    git = sh(["git", "-C", str(REPO), "rev-parse", "HEAD"], check=False).stdout.strip()
    atomic_json(cdir / "state.json", {"created": now_iso(), "git": git, "planned": len(items),
                                      "completed": [], "failed": {}, "current": None,
                                      "profile": None, "pfcp": None, "calibration": {}})
    counts = {}
    for c in items:
        counts[c["block"]] = counts.get(c["block"], 0) + 1
    print(cdir)
    print(json.dumps(counts, indent=1))


# --------------------------------------------------------------------- environment

def trex_up():
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 4501), timeout=2):
            return True
    except OSError:
        return False


def ensure_trex(cdir):
    """(Re)start the TRex server if it is not answering. No watchdog: a slow
    capture RPC (file I/O) must not abort the server mid-campaign."""
    if trex_up():
        return
    log(cdir, "TRex server not answering on 4501; (re)starting it with --no-watchdog")
    sh("sudo -n pkill -f '_t-rex-64' ; sleep 3", check=False)
    lib, scripts = ENV["rdma_lib"], ENV["trex_scripts"]
    cmd = (f"cd {shlex.quote(scripts)} && sudo -n setsid nohup env "
           f"LD_PRELOAD={lib}/libibverbs.so.1:{lib}/libmlx5.so.1 "
           f"LD_LIBRARY_PATH={lib}:{scripts}/so/x86_64 "
           f"./t-rex-64 -i --stl --no-ofed-check --no-scapy-server --no-watchdog "
           f"--cfg {shlex.quote(ENV['trex_cfg'])} >> {Path.home()}/trex-server.log 2>&1 < /dev/null &")
    sh(cmd, check=False)
    for _ in range(60):
        time.sleep(2)
        if trex_up():
            time.sleep(5)
            log(cdir, "TRex server is up")
            return
    raise RuntimeError("TRex server did not come up within 120 s")


_RX_READY = False


def ensure_rx_path(cdir):
    """Receiver hygiene on node-ue (RETURN NIC):
    - background traffic (inner UDP dport 9001) is dropped by an ntuple rule
      in NIC hardware, so it never fills the kernel RX ring; rx_packets_phy
      still counts it (used for background throughput);
    - RX ring at its maximum.
    Probes (dport 9000) are the only packets that reach the kernel/tcpdump."""
    global _RX_READY
    if _RX_READY:
        return
    i = ENV["return_if"]
    rings = sh(["sudo", "-n", "ethtool", "-g", i], check=False).stdout
    mx = None
    for line in rings.splitlines():
        if line.strip().startswith("RX:") and mx is None:
            mx = line.split()[-1]
    if mx and mx.isdigit():
        sh(["sudo", "-n", "ethtool", "-G", i, "rx", mx], check=False)
    sh(["sudo", "-n", "ethtool", "-K", i, "ntuple", "on"], check=False)
    rules = sh(["sudo", "-n", "ethtool", "-n", i], check=False).stdout
    if "Dest port: 9001" not in rules:
        sh(["sudo", "-n", "ethtool", "-N", i, "flow-type", "udp4", "dst-port", "9001", "action", "-1"])
        rules = sh(["sudo", "-n", "ethtool", "-n", i]).stdout
    if "Dest port: 9001" not in rules:
        raise RuntimeError("could not install the RETURN ntuple drop rule for dport 9001")
    (Path(cdir) / "rx_path.txt").write_text(
        sh(["sudo", "-n", "ethtool", "-g", i], check=False).stdout + "\n" + rules)
    log(cdir, f"RX path ready on {i}: ring rx={mx}, background dport 9001 dropped in NIC")
    _RX_READY = True


def current_profile():
    """Profile actually deployed on node-upf, or None if BESS is not healthy."""
    p = ssh(f"sudo -n docker inspect bess --format '{{{{.Config.Image}}}} {{{{.State.Running}}}}' 2>/dev/null; "
            f"grep -o '\"n6_bps\": *[0-9]*' {ENV['upf_repo']}/.runtime/upf/config/upf.jsonc 2>/dev/null",
            check=False, timeout=60).stdout.split()
    if len(p) < 2 or p[1] != "true":
        return None
    image = p[0]
    n6 = int(p[-1]) if p[-1].isdigit() else 0
    if "tas-ptp-realtime-v3-trace" in image:
        return "tas-nopol" if n6 > 1_000_000_000 else "tas"
    if image.endswith("slice-metrics-mlx5"):
        return "stock"
    return None

def ensure_profile(cdir, state, profile):
    if state.get("profile") == profile:
        return
    if state.get("profile") is None and current_profile() == profile:
        try:
            upf_ctl("snapshot", timeout=60)
            log(cdir, f"UPF already in profile {profile}; no redeploy")
            state["profile"] = profile
            save_state(cdir, state)
            return
        except Exception:  # noqa: BLE001
            pass
    log(cdir, f"deploying UPF profile {profile}")
    out = ssh(f"cd {ENV['upf_repo']} && bash upf/deploy-profile.sh {profile}", timeout=900).stdout
    info = json.loads(out.strip().splitlines()[-1])
    if (profile == "stock") == bool(info["tasqueue"]):
        raise RuntimeError(f"profile {profile} deployed with tasqueue={info['tasqueue']}")
    atomic_json(Path(cdir) / f"deploy_{profile}_{int(time.time())}.json", info)
    state["profile"], state["pfcp"] = profile, None
    save_state(cdir, state)


def ensure_pfcp(cdir, state, k, mbr):
    want = [int(k), int(mbr)]
    if state.get("pfcp") == want:
        return
    log(cdir, f"recreating PFCP sessions K={k} MBR={mbr} kbps")
    out = sh(["bash", str(START_SLICES), str(k)], env={"MBR_KBPS": str(mbr)}, timeout=300).stdout
    if "PFCP pronto" not in out:
        raise RuntimeError("PFCP recreation did not finish:\n" + out[-1500:])
    (Path(cdir) / "pfcp_last.log").write_text(out)
    state["pfcp"] = want
    save_state(cdir, state)


def configure(cfg, rdir):
    if cfg["profile"] == "stock":
        return None
    sched = make_schedule(cfg)
    atomic_json(rdir / "schedule_requested.json", sched)
    res = upf_ctl("configure", {"schedule": sched, "mode": cfg["mode"]})
    atomic_json(rdir / "schedule_actual.json", res)
    got = sorted(int(c["qfi"]) for c in res["get_schedule"].get("classes", []))
    if got != sorted(c["qfi"] for c in sched["classes"]):
        raise RuntimeError(f"schedule QFI mismatch: {got}")
    return sched


# ------------------------------------------------------------------------ workload

def build_spec(cfg, name, rdir, run_tag, warmup=False):
    k = int(cfg["k"])
    spec = {"name": name, "run_tag": run_tag, "meta_out": str(rdir / ("warmup_meta.json" if warmup else "meta.json")),
            "topology": ENV["topology"], "duration_s": float(cfg.get("duration_s", 0))}
    probes = []
    if warmup:
        sess = sorted({int(s) for s in cfg.get("probes_by_session", {})} or range(1, k + 1))
        for s in sess:
            probes.append({"session": s, "pps": cfg["warmup"]["pps"], "total": cfg["warmup"]["total"]})
        spec["probes"], spec["duration_s"] = probes, 0
        return spec
    if "probes_by_session" in cfg:
        for s, p in cfg["probes_by_session"].items():
            probes.append({"session": int(s), **p})
    elif "probes" in cfg:
        for s in range(1, k + 1):
            probes.append({"session": s, **cfg["probes"]})
    spec["probes"] = probes
    bgs = []
    bg = cfg.get("background")
    if bg:
        b = dict(bg)
        if "sessions" not in b:
            b["sessions"] = list(range(int(b.pop("sessions_from", 1)), k + 1))
        if "mbps_total" not in b:
            b["mbps_total"] = float(b.get("rho", 0)) * 1000.0
        b["seed"] = cfg.get("seed", 0)
        bgs.append(b)
    for j, e in enumerate(cfg.get("extra_background", [])):
        bgs.append({**e, "seed": cfg.get("seed", 0) + 17 + j})
    if bgs:
        spec["background"] = bgs[0]
        spec["extra_background"] = bgs[1:]
    return spec


def run_workload(spec, rdir, label):
    spath = rdir / f"{label}_spec.json"
    atomic_json(spath, spec)
    p = sh([sys.executable, str(WORKLOAD), str(spath)], timeout=900,
           env={"PYTHONPATH": ENV["trex_python"]})
    (rdir / f"{label}_workload.log").write_text(p.stdout + p.stderr)
    return json.loads(Path(spec["meta_out"]).read_text())


def fetch_tx(name, dest):
    for cand in (Path(ENV["trex_scripts"]) / "tmp" / f"{name}.pcapng", Path("/tmp") / f"{name}.pcapng"):
        if sh(["sudo", "-n", "test", "-f", str(cand)], check=False).returncode == 0:
            sh(["sudo", "-n", "mv", str(cand), str(dest)])
            sh(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(dest)])
            return
    raise RuntimeError(f"TRex capture {name}.pcapng not found")


def start_rx(path):
    # --immediate-mode + -U: every packet is delivered and written at once.
    # The capture is stopped by signalling tcpdump itself (stop_rx), never sudo.
    return subprocess.Popen(["sudo", "-n", "tcpdump", "--immediate-mode", "-U", "-B", "262144",
                             "-ni", ENV["return_if"], "-Q", "in",
                             "-j", "adapter_unsynced", "--time-stamp-precision=nano",
                             "-w", str(path), "udp and dst port 9000"],
                            stdout=subprocess.DEVNULL, stderr=open(str(path) + ".stderr", "w"))


def stop_rx(proc, path):
    time.sleep(1.0)
    pat = f"^tcpdump .* -w {path} "  # the tcpdump process only, not its sudo parent
    sh(["sudo", "-n", "pkill", "-INT", "-f", pat], check=False)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        sh(["sudo", "-n", "pkill", "-9", "-f", pat], check=False)
        proc.wait(timeout=10)
    sh(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(path)], check=False)
    return Path(str(path) + ".stderr").read_text().strip()


def counter_delta(before, after):
    d = {"sinks": {}, "ports": {}, "tcs": {}}
    for n, v in after.get("sinks", {}).items():
        dv = v - before.get("sinks", {}).get(n, 0)
        if dv:
            d["sinks"][n] = dv
    for n, v in after.get("ports", {}).items():
        b = before.get("ports", {}).get(n, {})
        d["ports"][n] = {k: v[k] - b.get(k, 0) for k in v}
    for n, v in after.get("tcs", {}).items():
        b = before.get("tcs", {}).get(n, {})
        if "cycles" in v and "cycles" in b:
            dc, dp = v["cycles"] - b["cycles"], v["packets"] - b["packets"]
            d["tcs"][n] = {"cycles": dc, "packets": dp, "count": v["count"] - b["count"],
                           "cycles_per_packet": dc / dp if dp else None,
                           "seconds": v["timestamp"] - b["timestamp"]}
    d["qos_gates"] = {}
    for mod, gates in after.get("qos_gates", {}).items():
        bg = before.get("qos_gates", {}).get(mod, {})
        dd = {g: v - bg.get(g, 0) for g, v in gates.items() if v - bg.get(g, 0)}
        if dd:
            d["qos_gates"][mod] = dd
    ta, tb = after.get("tas_status"), before.get("tas_status")
    if ta and tb:
        d["tas"] = {k: int(ta[k]) - int(tb.get(k, 0)) for k in ta
                    if isinstance(ta[k], (int, str)) and str(ta[k]).lstrip("-").isdigit()}
    return d


# --------------------------------------------------------------------------- runs

def execute_run(cdir, state, cfg):
    rdir = Path(cdir) / "runs" / cfg["id"]
    if rdir.exists():
        shutil.rmtree(rdir)  # incomplete earlier attempt
    rdir.mkdir(parents=True)
    atomic_json(rdir / "config.json", cfg)
    ensure_trex(cdir)
    ensure_rx_path(cdir)
    ensure_profile(cdir, state, cfg["profile"])
    ensure_pfcp(cdir, state, cfg["k"], cfg["mbr_kbps"])
    configure(cfg, rdir)
    tas = cfg["profile"] != "stock"
    run_tag = (zlib.crc32(f"{cfg['id']}:{time.time_ns()}".encode()) % (2**31 - 2)) + 1
    name = f"rv_{int(time.time() * 1000)}"

    # warm-up (discarded): wakes the worker, touches queues and buffers
    run_workload(build_spec(cfg, name + "_w", rdir, (run_tag ^ 0x55AA55AA) or 1, warmup=True), rdir, "warmup")
    fetch_tx(name + "_w", rdir / "warmup_tx.pcapng")
    time.sleep(float(cfg["settle_s"]))

    if cfg["kind"] == "sync":
        spec = build_sync_spec(cfg, state, name, rdir, run_tag)
    else:
        spec = build_spec(cfg, name, rdir, run_tag)
    before = upf_ctl("snapshot")
    eth_b = ethtool_return()
    if tas:
        upf_ctl("trace_start", {"capacity": cfg["trace_capacity"]})
    rx = start_rx(rdir / "rx_hw.pcap")
    time.sleep(1.0)
    try:
        meta = run_workload(spec, rdir, "run")
        time.sleep(1.5)
    finally:
        tcpdump_err = stop_rx(rx, rdir / "rx_hw.pcap")
        if tas:
            upf_ctl("trace_stop")
    after = upf_ctl("snapshot")
    eth_a = ethtool_return()
    atomic_json(rdir / "upf_before.json", before)
    atomic_json(rdir / "upf_after.json", after)
    snap = dict(after)
    if not tas:  # stock UPF: application windows are the same calendar, used only to score C
        snap["get_schedule"] = make_schedule(cfg)
        snap["windows_source"] = "application windows (stock UPF has no gate)"
    atomic_json(rdir / "snapshot.json", snap)
    fetch_tx(name, rdir / "tx.pcapng")
    if tas:
        inner = f"/tmp/{name}.bin"
        upf_ctl("trace_dump", {"path": inner})
        ssh(f"sudo -n docker cp bess:{inner} /tmp/{name}.bin && sudo -n docker exec bess rm -f {inner} "
            f"&& sudo -n chown $(id -u):$(id -g) /tmp/{name}.bin")
        sh(["scp", "-q", "-i", ENV["ssh_key"], "-o", "BatchMode=yes",
            f"{ENV['upf_host']}:/tmp/{name}.bin", str(rdir / "trace.bin")])
        ssh(f"rm -f /tmp/{name}.bin", check=False)
    jcmd = [sys.executable, str(JOIN), "--tx", str(rdir / "tx.pcapng"), "--rx", str(rdir / "rx_hw.pcap"),
            "--meta", str(rdir / "meta.json"), "--snapshot", str(rdir / "snapshot.json"),
            "--out", str(rdir), "--loss-expected"]
    jcmd += ["--trace", str(rdir / "trace.bin")] if tas else ["--no-trace"]
    if cfg.get("deadline_us"):
        jcmd += ["--deadline-us", str(cfg["deadline_us"])]
    jp = sh(jcmd, check=False, timeout=900)
    (rdir / "join.log").write_text(jp.stdout + jp.stderr)
    val = json.loads((rdir / "validation.json").read_text())
    delta = counter_delta(before, after)
    eth = {k: eth_a.get(k, 0) - eth_b.get(k, 0) for k in eth_a
           if any(s in k for s in ("rx_packets", "rx_bytes", "discard", "drop", "out_of_buffer", "missed"))}
    probes_rx = val["rx"]["probes"]
    kdrop = None  # None = tcpdump did not report its statistics (unclean stop)
    for line in tcpdump_err.splitlines():
        if "dropped by kernel" in line:
            kdrop = int(line.split()[0])
    receiver = {"rx_out_of_buffer": eth.get("rx_out_of_buffer", 0),
                "rx_discards_phy": eth.get("rx_discards_phy", 0),
                "tcpdump_kernel_drops": kdrop}
    receiver_clean = all(v == 0 for v in receiver.values())  # None != 0 -> unclean
    summary = {
        "receiver": receiver, "receiver_clean": receiver_clean,
        "id": cfg["id"], "block": cfg["block"], "point": cfg["point"], "mode": cfg["mode"],
        "rep": cfg.get("rep"), "seed": cfg.get("seed"), "profile": cfg["profile"],
        "valid": bool(val["pass"]) and receiver_clean, "checks": val["checks"],
        "loss_accounting": val["loss_accounting"],
        "tcpdump": tcpdump_err.splitlines()[-3:],
        "trex_port0": meta.get("trex_port0"),
        "background_sent": meta.get("background_packets_sent"),
        "return_nic_delta": eth,
        "background_received_est": (eth.get("rx_packets_phy", 0) - probes_rx) if meta.get("background") else 0,
        "upf_delta": delta,
        "timing_ns": val["timing_ns"],
    }
    atomic_json(rdir / "summary.json", summary)
    append_rows(cdir, cfg, rdir, summary)
    if not val["pass"]:
        raise RuntimeError(f"integrity checks failed: {[k for k, v in val['checks'].items() if not v]}")
    if not receiver_clean:
        raise RuntimeError(f"receiver dropped packets (measurement artefact, run invalid): {receiver}")


def append_rows(cdir, cfg, rdir, summary):
    path = Path(cdir) / f"{cfg['block']}.csv"
    rows = list(csv.DictReader(open(rdir / "per_session.csv"))) if (rdir / "per_session.csv").exists() else []
    base = {"id": cfg["id"], "point": cfg["point"], "mode": cfg["mode"], "rep": cfg.get("rep"),
            "seed": cfg.get("seed"), "valid": summary["valid"],
            "background_sent": summary["background_sent"],
            "background_received_est": summary["background_received_est"],
            "upf_sink_drops": sum(summary["upf_delta"]["sinks"].values()),
            "upf_sinks_nonzero": json.dumps(summary["upf_delta"]["sinks"], sort_keys=True),
            "qos_gates_nonzero": json.dumps(summary["upf_delta"].get("qos_gates", {}), sort_keys=True),
            "slice_meter_red": summary["upf_delta"].get("qos_gates", {}).get("sliceMeter", {}).get("3", 0),
            "tas_queue_full_drops": summary["upf_delta"].get("tas", {}).get("queue_full_drops", ""),
            "tas_late_drops": summary["upf_delta"].get("tas", {}).get("late_drops", ""),
            "return_rx_discards": summary["return_nic_delta"].get("rx_discards_phy", ""),
            "rx_out_of_buffer": summary["receiver"]["rx_out_of_buffer"],
            "tcpdump_kernel_drops": summary["receiver"]["tcpdump_kernel_drops"]}
    out = [{**base, **r} for r in rows] or [base]
    new = not path.exists()
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0].keys()), extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(out)


# ------------------------------------------------------------- synchronized talker

def build_sync_spec(cfg, state, name, rdir, run_tag, calib=None):
    sched = make_schedule(cfg)
    sy = cfg["sync"]
    cal = calib or state["calibration"].get(cfg["block"]) or {"start_latency_us": 0.0}
    sigma = float(sy.get("pdv_sigma_us", 0))
    pdv = {"dist": "none"} if sigma == 0 else {"dist": "normal", "mean_us": 3 * sigma, "sigma_us": sigma}
    phases = {str(c["qfi"]): c["window_start_ns"] / 1000 + float(sy.get("target_offset_us", 20))
              for c in sched["classes"] if not c["best_effort"]}
    return {"name": name, "run_tag": run_tag, "meta_out": str(rdir / "meta.json"),
            "topology": ENV["topology"],
            "sync": {"sessions": list(range(1, int(cfg["k"]) + 1)), "pps": sy["pps"], "total": sy["total"],
                     "substreams": int(sy.get("substreams", 50)),
                     "cycle_us": sched["hyperperiod_ns"] / 1000, "arrival_phase_us": phases,
                     "start_latency_us": cal["start_latency_us"], "pdv": pdv, "seed": cfg.get("seed", 0)}}


def _sync_offsets(lib, meta, recs, run_tag):
    """Per packet: q_i - planned arrival (ns), planned = t_call + isg + k*sub_period."""
    q = {r["probe_id"]: r["q_ns"] for r in recs
         if r["flags"] & lib.FLAG_PROBE_VALID and r["run_tag"] == run_tag}
    t_call = meta["sync_call_realtime_ns"]
    out = []
    for st in meta["streams"]:
        for k in range(st["count"]):
            pid = st["probe_id_base"] + k
            if pid in q:
                planned = t_call + (st["isg_us"] + k * st["sub_period_us"]) * 1000
                out.append(q[pid] - planned)
    return out


def calibrate_sync(cdir, state, block, cfg, runs=3):
    """sigma = 0 and zero latency: start latency (call -> arrival at TasQueue),
    measured on q_i (UPF clock). Three runs give the run-to-run repeatability,
    which bounds how precisely a talker can be phase-locked to the gate."""
    log(cdir, f"calibrating synchronized talker for {block} ({runs} runs)")
    c = deep_merge(cfg, {"mode": "passthrough", "sync": {"pdv_sigma_us": 0}, "rep": 0,
                         "id": f"calib__{block}"})
    rdir = Path(cdir) / "calibration" / block
    if rdir.exists():
        shutil.rmtree(rdir)
    rdir.mkdir(parents=True)
    ensure_trex(cdir)
    ensure_rx_path(cdir)
    ensure_profile(cdir, state, c["profile"])
    ensure_pfcp(cdir, state, c["k"], c["mbr_kbps"])
    configure(c, rdir)
    sys.path.insert(0, str(JOIN.parent))
    import probe_trace_lib as lib
    per_run = []
    for i in range(runs):
        sub = rdir / f"run{i}"
        sub.mkdir()
        name = f"rvcal_{int(time.time() * 1000)}"
        tag = 0x0CA1B000 + i
        spec = build_sync_spec(c, state, name, sub, tag, calib={"start_latency_us": 0.0})
        upf_ctl("trace_start", {"capacity": c["trace_capacity"]})
        meta = run_workload(spec, sub, "calib")
        upf_ctl("trace_stop")
        fetch_tx(name, sub / "tx.pcapng")
        upf_ctl("trace_dump", {"path": f"/tmp/{name}.bin"})
        ssh(f"sudo -n docker cp bess:/tmp/{name}.bin /tmp/{name}.bin && sudo -n chown $(id -u):$(id -g) /tmp/{name}.bin")
        sh(["scp", "-q", "-i", ENV["ssh_key"], "-o", "BatchMode=yes", f"{ENV['upf_host']}:/tmp/{name}.bin",
            str(sub / "trace.bin")])
        _, recs = lib.read_trace(sub / "trace.bin")
        off = sorted(_sync_offsets(lib, meta, recs, tag))
        if not off:
            raise RuntimeError("calibration: no probe reached TasQueue")
        n = len(off)
        per_run.append({"median_us": off[n // 2] / 1000, "iqr_us": (off[3 * n // 4] - off[n // 4]) / 1000,
                        "p1_us": off[n // 100] / 1000, "p99_us": off[(99 * n) // 100] / 1000, "n": n})
    med = [r["median_us"] for r in per_run]
    cal = {"start_latency_us": statistics.median(med),
           "run_to_run_range_us": max(med) - min(med), "per_run": per_run,
           "method": "median(q_i - planned arrival), q_i from the TasQueue trace (UPF CLOCK_REALTIME)"}
    atomic_json(rdir / "calibration.json", cal)
    state["calibration"][block] = cal
    save_state(cdir, state)
    log(cdir, f"calibration {block}: latency {cal['start_latency_us']:.1f} us, "
              f"run-to-run range {cal['run_to_run_range_us']:.1f} us, within-run IQR "
              f"{[round(r['iqr_us'], 1) for r in per_run]}")


# ---------------------------------------------------------------------- capacity

def _tc_shares(tcs):
    tot = sum(v.get("cycles", 0) for v in tcs.values() if isinstance(v, dict))
    return {n: (v.get("cycles", 0) / tot if tot else None) for n, v in tcs.items() if isinstance(v, dict)}


def capacity_step(cdir, state, cfg, rdir, mpps, label):
    fb = int(cfg["frame_bytes"])
    step = float(cfg["capacity"]["step_s"])
    mbps = mpps * 1e6 * fb * 8 / 1e6
    spec = {"name": f"rvcap_{int(time.time() * 1000)}", "run_tag": 1, "topology": ENV["topology"],
            "meta_out": str(rdir / f"{label}_meta.json"), "duration_s": step, "probes": [],
            "background": {"model": "cbr", "frame_bytes": fb, "mbps_total": mbps,
                           "sessions": list(range(1, int(cfg["k"]) + 1)), "seed": 1}}
    before, eth_b = upf_ctl("snapshot"), ethtool_return()
    meta = run_workload(spec, rdir, label)
    time.sleep(1.0)
    after, eth_a = upf_ctl("snapshot"), ethtool_return()  # raises if BESS is not healthy
    sh(["sudo", "-n", "rm", "-f", str(Path(ENV["trex_scripts"]) / "tmp" / f"{spec['name']}.pcapng"),
        f"/tmp/{spec['name']}.pcapng"], check=False)
    sent = int(meta["trex_port0"]["opackets"] or 0)
    rxd = eth_a.get("rx_packets_phy", 0) - eth_b.get("rx_packets_phy", 0)
    delta = counter_delta(before, after)
    n3 = next((v for k, v in delta["ports"].items() if "enp7s0np0" in k), {})
    res = {"label": label, "mpps_requested": mpps, "sent": sent, "achieved_mpps": sent / step / 1e6,
           "received": rxd, "loss": max(0, sent - rxd) / sent if sent else 1.0,
           "n3_inc_dropped": n3.get("inc_dropped", 0), "duration_s": step, "upf_delta": delta,
           "tc_cycle_share": _tc_shares(delta["tcs"]),
           "return_nic_delta": {k: eth_a.get(k, 0) - eth_b.get(k, 0) for k in eth_a
                                if "discard" in k or "out_of_buffer" in k or "rx_packets" in k}}
    atomic_json(rdir / f"{label}.json", res)
    with open(Path(cdir) / "B4_capacity_steps.csv", "a", newline="") as fh:
        w = csv.writer(fh)
        if fh.tell() == 0:
            w.writerow(["id", "mode", "frame_bytes", "label", "mpps_requested", "achieved_mpps", "sent",
                        "received", "loss", "n3_inc_dropped", "tasQueue_cycle_share", "tasQueue_cpp",
                        "n3_rx_cycle_share"])
        sh_ = res["tc_cycle_share"]
        tq = delta["tcs"].get("!leaf_tasQueue:0", {})
        w.writerow([cfg["id"], cfg["mode"], fb, label, mpps, f"{res['achieved_mpps']:.6f}", sent, rxd,
                    f"{res['loss']:.3e}", res["n3_inc_dropped"],
                    sh_.get("!leaf_tasQueue:0", ""), tq.get("cycles_per_packet", ""),
                    next((v for k, v in sh_.items() if "enp7s0np0" in k), "")])
    return res


def execute_capacity(cdir, state, cfg):
    """Rate grid, `trials` runs per rate. A rate is lossless when every trial
    has loss <= tolerance and TRex really sent >= 98 % of the requested rate.
    The lossless capacity is the highest rate below which every rate is
    lossless. Stops after two consecutive rates with loss > 1 %."""
    rdir = Path(cdir) / "runs" / cfg["id"]
    if rdir.exists():
        shutil.rmtree(rdir)
    rdir.mkdir(parents=True)
    atomic_json(rdir / "config.json", cfg)
    ensure_trex(cdir)
    ensure_rx_path(cdir)
    ensure_profile(cdir, state, cfg["profile"])
    ensure_pfcp(cdir, state, cfg["k"], cfg["mbr_kbps"])
    configure(cfg, rdir)
    cap = cfg["capacity"]
    tol, trials = float(cap["loss_tolerance"]), int(cap.get("trials", 2))
    grid, results, bad_streak = [], [], 0
    lossless, first_lossy, gen_limit = None, None, None
    still_monotone = True
    for r in cap["rates_mpps"]:
        tr = [capacity_step(cdir, state, cfg, rdir, r, f"r{r:g}_t{t}") for t in range(trials)]
        results += tr
        gen_ok = all(x["achieved_mpps"] >= 0.98 * r for x in tr)
        ok = gen_ok and all(x["loss"] <= tol for x in tr)
        grid.append({"mpps": r, "lossless": ok, "generator_ok": gen_ok,
                     "loss_max": max(x["loss"] for x in tr),
                     "achieved_mpps_min": min(x["achieved_mpps"] for x in tr)})
        if not gen_ok and gen_limit is None:
            gen_limit = r
        if ok and still_monotone:
            lossless = r
        elif not ok:
            still_monotone = False
            first_lossy = first_lossy or r
        bad_streak = bad_streak + 1 if max(x["loss"] for x in tr) > 0.01 else 0
        if bad_streak >= 2 or (gen_limit is not None and not ok):
            break
    idle = [x for x in results if x["mpps_requested"] == min(cap["rates_mpps"])]
    at = [x for x in results if lossless is not None and x["mpps_requested"] == lossless]
    med = lambda xs: statistics.median(xs) if xs else None
    tq_share = lambda xs: med([x["tc_cycle_share"].get("!leaf_tasQueue:0") for x in xs
                               if x["tc_cycle_share"].get("!leaf_tasQueue:0") is not None])
    summary = {"id": cfg["id"], "mode": cfg["mode"], "frame_bytes": cfg["frame_bytes"],
               "lossless_mpps": lossless, "first_lossy_mpps": first_lossy, "generator_limit_mpps": gen_limit,
               "grid": grid, "tasQueue_cycle_share_idle": tq_share(idle),
               "tasQueue_cycle_share_at_lossless": tq_share(at),
               "tasQueue_cpp_at_lossless": med([x["upf_delta"]["tcs"].get("!leaf_tasQueue:0", {}).get("cycles_per_packet")
                                                for x in at if x["upf_delta"]["tcs"].get("!leaf_tasQueue:0", {}).get("cycles_per_packet")]),
               "tolerance": tol, "trials": trials}
    atomic_json(rdir / "summary.json", summary)
    path = Path(cdir) / "B4_capacity.csv"
    new = not path.exists()
    with open(path, "a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["id", "mode", "frame_bytes", "lossless_mpps", "first_lossy_mpps", "generator_limit_mpps",
                        "tasQueue_cycle_share_idle", "tasQueue_cycle_share_at_lossless", "tasQueue_cpp_at_lossless",
                        "grid"])
        w.writerow([cfg["id"], cfg["mode"], cfg["frame_bytes"], lossless, first_lossy, gen_limit,
                    summary["tasQueue_cycle_share_idle"], summary["tasQueue_cycle_share_at_lossless"],
                    summary["tasQueue_cpp_at_lossless"], json.dumps(grid)])


# ------------------------------------------------------------------------ driver

def save_state(cdir, state):
    atomic_json(Path(cdir) / "state.json", state)


def cmd_run(args):
    cdir = Path(args.dir).resolve()
    (cdir / "runner.pid").write_text(str(os.getpid()))
    plan = json.loads((cdir / "plan.json").read_text())
    state = json.loads((cdir / "state.json").read_text())
    done = set(state["completed"])
    state["profile"], state["pfcp"] = None, None  # never trust a previous process
    log(cdir, f"runner start: {len(done)}/{len(plan)} completed")
    for attempt in (1, 2):
        for cfg in plan:
            if cfg["id"] in done or (attempt == 1 and cfg["id"] in state["failed"]
                                     and state["failed"][cfg["id"]].get("attempts", 0) >= 2):
                continue
            if attempt == 2 and cfg["id"] not in state["failed"]:
                continue
            if (cdir / "STOP").exists():
                log(cdir, "STOP file found; exiting")
                return
            state["current"] = cfg["id"]
            save_state(cdir, state)
            t0 = time.time()
            try:
                if cfg["kind"] == "sync" and cfg["block"] not in state["calibration"]:
                    calibrate_sync(cdir, state, cfg["block"], cfg)
                if cfg["kind"] == "capacity":
                    execute_capacity(cdir, state, cfg)
                else:
                    execute_run(cdir, state, cfg)
                state["completed"].append(cfg["id"])
                done.add(cfg["id"])
                state["failed"].pop(cfg["id"], None)
                log(cdir, f"OK   {cfg['id']} ({time.time() - t0:.0f}s) [{len(done)}/{len(plan)}]")
            except Exception as exc:  # noqa: BLE001
                f = state["failed"].setdefault(cfg["id"], {"attempts": 0})
                f["attempts"] += 1
                f["error"] = str(exc)[-1500:]
                f["when"] = now_iso()
                log(cdir, f"FAIL {cfg['id']}: {str(exc).splitlines()[0][:300]}")
                (cdir / "runs").mkdir(exist_ok=True)
                with open(cdir / "failures.log", "a") as fh:
                    fh.write(f"=== {now_iso()} {cfg['id']}\n{traceback.format_exc()}\n")
                state["profile"], state["pfcp"] = None, None  # force re-establish
            save_state(cdir, state)
    state["current"] = None
    save_state(cdir, state)
    log(cdir, f"runner end: {len(done)}/{len(plan)} completed, {len(state['failed'])} failed")


def cmd_status(args):
    cdir = Path(args.dir)
    plan = json.loads((cdir / "plan.json").read_text())
    st = json.loads((cdir / "state.json").read_text())
    by = {}
    for c in plan:
        b = by.setdefault(c["block"], [0, 0, 0])
        b[0] += 1
        b[1] += c["id"] in st["completed"]
        b[2] += c["id"] in st["failed"]
    print(f"completed {len(st['completed'])}/{len(plan)}  failed {len(st['failed'])}  current {st['current']}")
    for b, (n, d, f) in by.items():
        print(f"  {b:22s} {d:4d}/{n:<4d} failed {f}")
    pidf = cdir / "runner.pid"
    if pidf.exists():
        alive = Path(f"/proc/{pidf.read_text().strip()}").exists()
        print("runner:", "running" if alive else "not running", pidf.read_text().strip())


def cmd_one(args):
    cdir = Path(args.dir).resolve()
    plan = json.loads((cdir / "plan.json").read_text())
    state = json.loads((cdir / "state.json").read_text())
    cfg = next(c for c in plan if c["id"] == args.run_id)
    state["profile"], state["pfcp"] = args.assume_profile, None
    if cfg["kind"] == "sync" and cfg["block"] not in state["calibration"]:
        calibrate_sync(cdir, state, cfg["block"], cfg)
    (execute_capacity if cfg["kind"] == "capacity" else execute_run)(cdir, state, cfg)
    print(json.dumps(json.loads((cdir / "runs" / cfg["id"] / "summary.json").read_text()), indent=1)[:3000])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--blocks", default=None)
    p.add_argument("--reps", type=int, default=None)
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("preflight")
    p.add_argument("--blocks", default=None)
    p.set_defaults(fn=cmd_preflight)
    p = sub.add_parser("run")
    p.add_argument("dir")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("status")
    p.add_argument("dir")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("one")
    p.add_argument("dir")
    p.add_argument("run_id")
    p.add_argument("--assume-profile", default="tas",
                   help="profile currently deployed (avoids a redeploy)")
    p.set_defaults(fn=cmd_one)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
