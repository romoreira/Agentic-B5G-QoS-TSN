#!/usr/bin/env python3
"""Run paired, PTP referenced receiver-conformance rounds from node-ue.

Requires the published BESS image, active PFCP sessions, the rebuilt TRex
endpoint clock and fabric/capture_3classes.py on this node.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone


REPO = Path.home() / "Agentic-B5G-QoS-TSN"
CAPTURE = REPO / "fabric/capture_3classes.py"
EXPECTED_IMAGE = "moreirar/upf-bess:2.4.4-tas-ptp-realtime-v2-mlx5"
MODES = ("passthrough", "drain", "strict", "tas")


def call(argv, *, timeout=40, env=None):
    result = subprocess.run(argv, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=timeout, env=env)
    if result.returncode:
        raise RuntimeError(f"{shlex.join(argv)}: {result.returncode}\n{result.stdout}")
    return result.stdout


def ssh(args, command, *, timeout=40):
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if args.ssh_key:
        argv += ["-i", str(args.ssh_key)]
    return call(argv + [args.upf_host, command], timeout=timeout)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def dump(path, value):
    save(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def utc():
    return datetime.now(timezone.utc).isoformat()


def clock_evidence(args, directory, label):
    cmd = "systemctl is-active tas-phc2sys; timedatectl show -p NTPSynchronized; " \
          "sudo -n journalctl -u tas-phc2sys -n 12 --no-pager; " \
          "systemctl is-active tas-phc2sys-ctrl 2>/dev/null || true; " \
          "sudo -n journalctl -u tas-phc2sys-ctrl -n 12 --no-pager 2>/dev/null || true"
    ue_cmd = cmd + "; systemctl is-active tas-phc2sys-return; " \
             "sudo -n journalctl -u tas-phc2sys-return -n 12 --no-pager"
    save(directory / f"clock_ue_{label}.txt", call(["bash", "-lc", ue_cmd]))
    save(directory / f"clock_upf_{label}.txt", ssh(args, cmd))


def bess_command(args, command):
    code = '''import json,sys
sys.path.insert(0,"/opt/bess")
from pybess.bess import BESS
from google.protobuf.json_format import MessageToDict
b=BESS(); b.connect()
r=b.run_module_command("tasQueue","%s","EmptyArg",{})
print(json.dumps(MessageToDict(r,preserving_proto_field_name=True)))'''
    code = code % command
    remote = "sudo -n docker exec -i bess python3 -c " + shlex.quote(code)
    return json.loads(ssh(args, remote).strip().splitlines()[-1])


def module(args, name):
    return ssh(args, "sudo -n docker exec bess bessctl show module " + shlex.quote(name))


def preflight(args):
    if not CAPTURE.is_file():
        raise RuntimeError(f"Missing {CAPTURE}; update the UE checkout to the docs/ptp-reproducibility branch")
    if not args.topology.is_file():
        raise RuntimeError(f"Missing topology: {args.topology}")
    if args.ssh_key and not args.ssh_key.is_file():
        raise RuntimeError(f"Missing SSH key: {args.ssh_key}")
    if not args.trex_python.is_dir():
        raise RuntimeError(f"Missing TRex Python API: {args.trex_python}")
    if not args.capture_dir.is_dir():
        raise RuntimeError(f"Missing TRex server capture directory: {args.capture_dir}")
    running = call(["pgrep", "-af", "_t-rex-64"])
    if "--cfg /etc/trex_cfg-n3-dummy.yaml" not in running:
        raise RuntimeError("TRex must run with --cfg /etc/trex_cfg-n3-dummy.yaml; RETURN must be Linux-owned")
    ssh(args, "test $(hostname -s) = node-upf; sudo -n docker exec bess true")
    image = ssh(args, "sudo -n docker inspect bess --format '{{.Config.Image}}'").strip()
    if image != EXPECTED_IMAGE:
        raise RuntimeError(f"BESS image differs from reviewed build: {image}")
    if call(["systemctl", "is-active", "tas-phc2sys"]).strip() != "active":
        raise RuntimeError("node-ue tas-phc2sys is inactive")
    if call(["systemctl", "is-active", "tas-phc2sys-return"]).strip() != "active":
        raise RuntimeError("RETURN PHC /dev/ptp1 is not synchronized")
    if ssh(args, "systemctl is-active tas-phc2sys").strip() != "active":
        raise RuntimeError("node-upf tas-phc2sys is inactive")
    call([sys.executable, "-c", "from trex.stl.api import STLClient"],
         env={**os.environ, "PYTHONPATH": str(args.trex_python)})
    code = "from trex.stl.api import STLClient; c=STLClient(server='127.0.0.1'); c.connect(); c.disconnect()"
    call([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": str(args.trex_python)})
    call(["sudo", "-n", "tcpdump", "-i", "enp8s0np0", "-J"])
    return image


def schedule(args, mode):
    return ssh(args, "cd ~/Agentic-B5G-QoS-TSN && bash upf/configure-tas.sh " + mode,
               timeout=60)


def run_one(args, mode, rep, root, image):
    run_id = f"rep{rep:02d}_{mode}"
    directory = root / run_id
    if directory.exists():
        raise RuntimeError(f"Existing run, refusing to overwrite: {directory}")
    directory.mkdir(parents=True)
    capture_name = "tasrev_" + re.sub(r"[^a-zA-Z0-9_-]", "_", root.name) + "_" + run_id
    capture_path = args.capture_dir / (capture_name + ".pcapng")
    config = {"run_id": run_id, "mode": mode, "repetition": rep,
              "pps_per_class": args.pps, "packets_per_class": args.total,
              "phase_streams_per_class": args.phase_streams,
              "cycle_ns": 1_000_000, "phase_offset_ns": 0,
              "windows_ns": {"1": [0, 333_000], "2": [333_000, 666_000],
                             "3": [666_000, 1_000_000]},
              "theta_ns": 0, "theta_selected_before_runs": True,
              "tx_capture_clock": "TRex endpoint CLOCK_REALTIME",
              "rx_capture_clock": "kernel SO_TIMESTAMPING adapter_unsynced /dev/ptp1, disciplined from /dev/ptp2",
              "capture_timestamp_resolution": "TX 1 us PCAPNG; RX nanosecond PCAP",
              "image": image,
              "image_id": ssh(args, "sudo -n docker inspect bess --format '{{.Image}}'").strip(),
              "ue_git_head": call(["git", "-C", str(REPO), "rev-parse", "HEAD"]).strip(),
              "upf_git_head": ssh(args, "git -C ~/Agentic-B5G-QoS-TSN rev-parse HEAD").strip(),
              "topology_sha256": hashlib.sha256(args.topology.read_bytes()).hexdigest(),
              "started_utc": utc(), "capture_path": str(capture_path)}
    dump(directory / "config.json", config)
    try:
        save(directory / "configure_tas.log", schedule(args, mode))
        actual = bess_command(args, "get_schedule")
        expected = config["windows_ns"]
        if int(actual.get("hyperperiod_ns", 0)) != config["cycle_ns"] or \
           int(actual.get("phase_offset_ns", 0)) != 0 or len(actual.get("classes", [])) != 3:
            raise RuntimeError("UPF schedule does not match the declared three-class calendar")
        for entry in actual["classes"]:
            qfi = str(entry["qfi"])
            if qfi not in expected or [int(entry.get("window_start_ns", 0)),
                                       int(entry["window_end_ns"])] != expected[qfi]:
                raise RuntimeError(f"Unexpected UPF window: {entry}")
        dump(directory / "tas_schedule_actual.json", actual)
        clock_evidence(args, directory, "before")
        dump(directory / "tas_before.json", bess_command(args, "get_status"))
        for name in ("sliceMeter", "sliceMeterRed", "appQERMeterRed"):
            try:
                save(directory / f"module_{name}_before.txt", module(args, name))
            except RuntimeError as exc:
                save(directory / f"module_{name}_before_error.txt", str(exc))
        if capture_path.exists():
            raise RuntimeError(f"Server capture path already exists: {capture_path}")
        argv = [sys.executable, str(CAPTURE), "--name", capture_name,
                "--pps", str(args.pps), "--total", str(args.total),
                "--phase-streams", str(args.phase_streams),
                "--topology", str(args.topology), "--tx-only"]
        env = {**os.environ, "PYTHONPATH": str(args.trex_python)}
        rx_file = directory / "rx_hw.pcap"
        deadline = max(10, int(args.total / args.pps + 8))
        tcpdump_argv = ["sudo", "-n", "timeout", "--signal=INT", f"{deadline}s",
                        "tcpdump", "-U", "--time-stamp-precision=nano",
                        "-ni", "enp8s0np0", "-Q", "in", "-j", "adapter_unsynced",
                        "-s", "256", "-w", str(rx_file),
                        "ip and src net 17.0.0.0/8 and dst host 10.20.20.2 and udp dst port 9000"]
        with (directory / "tcpdump.log").open("w") as capture_log:
            proc = subprocess.Popen(tcpdump_argv, stdout=capture_log, stderr=subprocess.STDOUT)
            try:
                time.sleep(1)
                if proc.poll() is not None:
                    raise RuntimeError(f"tcpdump exited before transmission: {proc.returncode}")
                save(directory / "trex.log", call(argv, env=env, timeout=args.total / args.pps + 120))
                rc = proc.wait(timeout=deadline + 5)
                if rc not in (0, 124):
                    raise RuntimeError(f"tcpdump failed: {rc}; see tcpdump.log")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
        if not rx_file.is_file() or rx_file.stat().st_size <= 24:
            raise RuntimeError("No hardware RX packets captured; see tcpdump.log")
        if not capture_path.is_file():
            raise RuntimeError(f"TRex did not create {capture_path}")
        capture_bytes = capture_path.read_bytes()
        (directory / "tx.pcapng").write_bytes(capture_bytes)
        dump(directory / "capture_manifest.json", {
            "tx": {"bytes": len(capture_bytes), "sha256": hashlib.sha256(capture_bytes).hexdigest()},
            "rx": {"bytes": rx_file.stat().st_size,
                   "sha256": hashlib.sha256(rx_file.read_bytes()).hexdigest()}})
        dump(directory / "tas_after.json", bess_command(args, "get_status"))
        for name in ("sliceMeter", "sliceMeterRed", "appQERMeterRed"):
            try:
                save(directory / f"module_{name}_after.txt", module(args, name))
            except RuntimeError as exc:
                save(directory / f"module_{name}_after_error.txt", str(exc))
        clock_evidence(args, directory, "after")
        config["finished_utc"] = utc()
        dump(directory / "config.json", config)
        save(directory / "DONE", config["finished_utc"] + "\n")
    except Exception as exc:
        save(directory / "ERROR.txt", str(exc) + "\n")
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--upf-host", default="ubuntu@10.30.30.1")
    p.add_argument("--ssh-key", type=Path)
    p.add_argument("--topology", type=Path, default=REPO / "fabric-topology.env")
    p.add_argument("--trex-python", type=Path, default=Path("/opt/trex-current/automation/trex_control_plane/interactive"))
    p.add_argument("--capture-dir", type=Path, default=Path.home() / "trex-ptp-source/scripts/tmp")
    p.add_argument("--out", type=Path, default=REPO / "results/ptp_revision")
    p.add_argument("--repetitions", type=int, default=10)
    p.add_argument("--pps", type=float, default=100.0)
    p.add_argument("--total", type=int, default=1000)
    p.add_argument("--phase-streams", type=int, default=20)
    p.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    if args.repetitions < 1 or args.total < 1 or args.pps <= 0 or args.phase_streams < 1:
        p.error("repetitions, total, phase-streams and pps must be positive")
    if args.total % args.phase_streams:
        p.error("total must be divisible by phase-streams")
    image = preflight(args)
    if args.check:
        print("Preflight OK:", image)
        return
    root = args.out / datetime.now(timezone.utc).strftime("conformance_%Y%m%dT%H%M%SZ")
    root.mkdir(parents=True, exist_ok=False)
    dump(root / "plan.json", {"modes": args.modes, "repetitions": args.repetitions,
                             "pps": args.pps, "total": args.total,
                             "phase_streams": args.phase_streams,
                             "analysis": "analyze_conformance.py", "generated_utc": utc()})
    save(root / "initial_schedule.log", schedule(args, "tas"))
    print("Campaign:", root, flush=True)
    for rep in range(args.repetitions):
        order = args.modes[rep % len(args.modes):] + args.modes[:rep % len(args.modes)]
        for mode in order:
            print(f"{rep + 1}/{args.repetitions} {mode}", flush=True)
            run_one(args, mode, rep, root, image)


if __name__ == "__main__":
    main()
