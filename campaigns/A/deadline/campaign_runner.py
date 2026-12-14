#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPETITIONS = 10

HERE = Path(__file__).resolve().parent
REPO = Path(os.environ.get("TAS_UPF_REPO", HERE.parents[2]))
RESULTS_ROOT = REPO / "results" / "tas_upf_deadline_campaign_v1"
CAPACITY_REF = HERE / "capacity_reference.json"
LEGACY_RESULTS_ROOT = REPO / "results" / "reviewer_campaigns_paper_v4"

CAMPAIGNS = HERE / "campaigns.json"
TREX = HERE.parent / "trex_workload.py"
START_DYNAMIC = REPO / "pfcpsim-trex-lab" / "start-slices-dynamic.sh"
STOP_DYNAMIC = REPO / "pfcpsim-trex-lab" / "stop-slices-dynamic.sh"

TREX_PY = Path(os.environ.get("TREX_PY", "/opt/trex-current/automation/trex_control_plane/interactive"))
SSH_KEY = Path("/home/ubuntu/keys/slice_key")
UPF = "ubuntu@10.30.30.1"
NETDATA_BASE = "http://127.0.0.1:19999"

NETDATA_CHARTS = [
    "cgroup_bess.cpu",
    "cgroup_bess.cpu_limit",
    "cgroup_bess.mem_usage",
    "cgroup_bess.mem_utilization",
    "app.bessd_cpu_utilization",
    "app.bessd_mem_usage",
    "system.cpu",
    "system.load",
    "system.ram",
    "system.idlejitter",
    "net.enp7s0np0",
    "net_packets.enp7s0np0",
    "net_drops.enp7s0np0",
    "net_errors.enp7s0np0",
    "net.enp8s0np0",
    "net_packets.enp8s0np0",
    "net_drops.enp8s0np0",
    "net_errors.enp8s0np0",
]

MODE_VALUE = {"passthrough": 0, "drain": 1, "strict": 2, "tas": 3}

PROM_RE = re.compile(
    r'^(upf_slice_(?:packets|bytes|dropped_packets)_total)'
    r'\{([^}]*)\}\s+([0-9eE+.\-]+)\s*$'
)
LABEL_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="((?:\\.|[^"])*)"')


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def atomic_json(path: Path, obj: Any) -> None:
    atomic_text(path, json.dumps(obj, indent=2, sort_keys=True) + "\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    check: bool = True,
    timeout: float | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    e = os.environ.copy()
    if env:
        e.update(env)
    p = subprocess.run(
        cmd,
        env=e,
        text=True,
        input=input_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )
    if check and p.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n{p.stdout}")
    return p


def ssh(
    command: str,
    *,
    input_text: str | None = None,
    timeout: float = 30,
) -> str:
    cmd = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-i", str(SSH_KEY),
        UPF,
        command,
    ]
    return run(cmd, input_text=input_text, timeout=timeout).stdout


def shell_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


def log(msg: str, campaign_dir: Path | None = None) -> None:
    line = f"[{datetime.now().strftime('%F %T')}] {msg}"
    print(line, flush=True)
    if campaign_dir:
        with (campaign_dir / "progress.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    x = sorted(values)
    if len(x) == 1:
        return x[0]
    pos = (len(x) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return x[lo]
    alpha = pos - lo
    return x[lo] * (1 - alpha) + x[hi] * alpha


def write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        atomic_text(path, "")
        return

    fields: list[str] = []
    seen = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                fields.append(key)

    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def append_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return

    exists = path.exists() and path.stat().st_size > 0
    if exists:
        with path.open("r", newline="", encoding="utf-8") as f:
            fields = next(csv.reader(f))
    else:
        fields = list(rows[0].keys())

    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if not exists:
            writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())


def config_file() -> dict[str, Any]:
    return read_json(CAMPAIGNS)


def expand_campaign(name: str) -> list[dict[str, Any]]:
    all_cfg = config_file()
    if name not in all_cfg["campaigns"]:
        raise SystemExit(f"unknown campaign: {name}")

    base = dict(all_cfg["defaults"])
    spec = all_cfg["campaigns"][name]
    base.update(spec.get("override", {}))

    if "treatments" in spec:
        out = []
        for treatment in spec["treatments"]:
            cfg = dict(base)
            cfg.update(treatment)
            out.append(cfg)
        return out

    vary = spec.get("vary", {})
    if not vary:
        return [base]

    keys = list(vary)
    out = []
    for combo in itertools.product(*[vary[k] for k in keys]):
        cfg = dict(base)
        for key, value in zip(keys, combo):
            cfg[key] = value
        out.append(cfg)
    return out


def label_for(name: str, cfg: dict[str, Any]) -> str:
    if cfg.get("label"):
        return str(cfg["label"])
    if name == "scalability":
        return f"K-{cfg['k']}"
    if name == "hyperperiod":
        return f"T-{cfg['hyperperiod_us']}us"
    if name == "packet_size":
        return f"pkt-{cfg['packet_size']}B"
    if name == "queue_size":
        return f"queue-{cfg['queue_size']}"
    if name == "load":
        return (
            f"rho-{float(cfg['capacity_fraction']):.2f}"
            .replace(".", "p")
        )
    if name == "scheduler":
        return f"mode-{cfg['mode']}"
    if name == "traffic_model":
        return f"traffic-{cfg['traffic_model']}"
    if name == "e2e_reference":
        return f"mode-{cfg['mode']}"
    if name == "deadline_hyperperiod":
        return f"T-{cfg['hyperperiod_us']}us"
    if name == "deadline_load":
        return (f"rho-{float(cfg['capacity_fraction']):.2f}".replace(".", "p"))
    if name == "deadline_traffic":
        return f"traffic-{cfg['traffic_model']}"
    if name == "deadline_scalability":
        return f"K-{cfg['k']}"
    return "treatment"


def build_plan(
    name: str,
    treatments: list[dict[str, Any]],
    seed: int,
) -> list[dict[str, Any]]:
    plan = []
    idx = 0
    for rep in range(1, REPETITIONS + 1):
        block = [dict(x) for x in treatments]
        random.Random(seed + rep).shuffle(block)
        for cfg in block:
            idx += 1
            plan.append(
                {
                    "index": idx,
                    "repetition": rep,
                    "label": label_for(name, cfg),
                    "config": cfg,
                }
            )
    return plan


def validate_k(k: int) -> None:
    if not (1 <= k <= 63):
        raise ValueError("K must be 1..63")


def weighted_slots(total_slots: int, weights: list[float]) -> list[int]:
    if any(w <= 0 for w in weights):
        raise ValueError("gate weights must be positive")

    exact = [total_slots * w / sum(weights) for w in weights]
    base = [math.floor(x) for x in exact]
    remainder = total_slots - sum(base)
    order = sorted(
        range(len(weights)),
        key=lambda i: (exact[i] - base[i], -i),
        reverse=True,
    )
    for i in order[:remainder]:
        base[i] += 1

    if any(x <= 0 for x in base):
        raise ValueError("at least one class received zero slots")
    return [int(x) for x in base]


def gate_weights_for(cfg: dict[str, Any]) -> list[float]:
    k = int(cfg["k"])
    weights = cfg.get("gate_weights")
    if weights is None or weights == "equal":
        return [1.0] * k
    if len(weights) != k:
        raise ValueError(f"gate_weights has {len(weights)} values, expected {k}")
    return [float(x) for x in weights]


def traffic_weights_for(cfg: dict[str, Any]) -> list[float]:
    k = int(cfg["k"])
    weights = cfg.get("traffic_weights")
    if weights is None or weights == "equal":
        return [1.0] * k
    if len(weights) != k:
        raise ValueError(f"traffic_weights has {len(weights)} values, expected {k}")
    return [float(x) for x in weights]


def make_schedule(cfg: dict[str, Any]) -> dict[str, Any]:
    k = int(cfg["k"])
    validate_k(k)

    hp_ns = int(cfg["hyperperiod_us"]) * 1000
    slot_ns = int(cfg.get("slot_us", 1)) * 1000
    if hp_ns % slot_ns:
        raise ValueError("hyperperiod must be divisible by slot size")

    total_slots = hp_ns // slot_ns
    slots = weighted_slots(total_slots, gate_weights_for(cfg))

    classes = []
    cursor = 0
    for i, nslots in enumerate(slots, start=1):
        start_ns = cursor * slot_ns
        cursor += nslots
        end_ns = cursor * slot_ns
        window_ns = end_ns - start_ns
        deadline_policy = str(cfg.get("deadline_policy", "fixed"))
        if deadline_policy == "closed_interval":
            max_hold_ns = (hp_ns - window_ns) + int(cfg.get("deadline_guard_us", 0)) * 1000
        elif deadline_policy == "hyperperiod":
            max_hold_ns = hp_ns + int(cfg.get("deadline_guard_us", 0)) * 1000
        elif deadline_policy == "fixed":
            max_hold_ns = int(cfg.get("max_hold_us", 5000)) * 1000
        else:
            raise ValueError(f"unknown deadline_policy: {deadline_policy}")
        classes.append(
            {
                "class_id": i,
                "qfi": i,
                "enabled": True,
                "best_effort": False,
                "window_start_ns": start_ns,
                "window_end_ns": end_ns,
                "max_hold_ns": max_hold_ns,
                "priority": i - 1,
                "queue_size": int(cfg["queue_size"]),
            }
        )

    return {
        "hyperperiod_ns": hp_ns,
        "slot_ns": slot_ns,
        "phase_offset_ns": int(cfg.get("phase_offset_ns", 0)),
        "late_policy": int(cfg.get("late_policy", 0)),
        "classes": classes,
    }


def recreate_pfcp(
    k: int,
    run_dir: Path,
    mbr_kbps_per_slice: int,
) -> None:
    validate_k(k)
    p = run(
        [str(START_DYNAMIC), str(k)],
        env={"MBR_KBPS": str(int(mbr_kbps_per_slice))},
        timeout=180,
    )
    atomic_text(run_dir / "pfcp_recreate.log", p.stdout)


def remote_bess(command: str) -> dict[str, Any]:
    py = f'''
import json, sys
sys.path.insert(0, "/opt/bess")
from pybess.bess import BESS
from google.protobuf.json_format import MessageToDict
b=BESS()
b.connect()
r=b.run_module_command("tasQueue","{command}","EmptyArg",{{}})
print(json.dumps(MessageToDict(r, preserving_proto_field_name=True)))
'''
    out = ssh(
        "sudo docker exec -i bess python3 -",
        input_text=py,
        timeout=30,
    )
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise RuntimeError(out)


def configure_tas(cfg: dict[str, Any], run_dir: Path) -> None:
    schedule = make_schedule(cfg)
    atomic_json(run_dir / "tas_schedule_requested.json", schedule)

    mode = MODE_VALUE[str(cfg["mode"]).lower()]
    py = f'''
import json, sys
sys.path.insert(0, "/opt/bess")
from pybess.bess import BESS
from google.protobuf.json_format import MessageToDict
b=BESS()
b.connect()
schedule={repr(schedule)}
b.pause_all()
try:
    b.run_module_command("tasQueue","set_schedule","TasQueueCommandSetScheduleArg",schedule)
    b.run_module_command("tasQueue","set_mode","TasQueueCommandSetModeArg",{{"mode":{mode}}})
finally:
    b.resume_all()
r=b.run_module_command("tasQueue","get_schedule","EmptyArg",{{}})
print(json.dumps(MessageToDict(r, preserving_proto_field_name=True)))
'''
    out = ssh(
        "sudo docker exec -i bess python3 -",
        input_text=py,
        timeout=30,
    )

    actual = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            actual = json.loads(line)
            break

    if actual is None:
        raise RuntimeError(out)

    atomic_json(run_dir / "tas_schedule_actual.json", actual)

    # get_schedule does not expose an active_classes field in this build.
    # Validate the schedule by the actual returned class list instead.
    actual_classes = actual.get("classes", []) or []
    expected_k = int(cfg["k"])

    if len(actual_classes) != expected_k:
        raise RuntimeError(
            f"schedule class count mismatch: expected={expected_k} "
            f"actual={len(actual_classes)}"
        )

    actual_qfis = sorted(
        int(row.get("qfi", -1))
        for row in actual_classes
    )
    expected_qfis = list(range(1, expected_k + 1))

    if actual_qfis != expected_qfis:
        raise RuntimeError(
            f"schedule QFI mismatch: expected={expected_qfis} "
            f"actual={actual_qfis}"
        )


def reset_tas() -> None:
    ssh(
        "sudo docker exec bess /opt/bess/bessctl/bessctl "
        "command module tasQueue reset_stats EmptyArg",
        timeout=30,
    )


def discover_metrics_url() -> str:
    forced = os.environ.get("UPF_METRICS_URL", "").strip()
    if forced:
        return forced

    shell = r'''
for p in $(ss -ltnH 2>/dev/null | awk '{print $4}' | sed -E 's/.*:([0-9]+)$/\1/' | sort -nu); do
  u="http://127.0.0.1:${p}/metrics"
  body="$(curl -fsS --max-time 0.6 "$u" 2>/dev/null || true)"
  if printf '%s\n' "$body" | grep -q '^upf_slice_packets_total'; then
    printf '%s\n' "$u"
    exit 0
  fi
done
exit 1
'''
    out = ssh(shell, timeout=25).strip()
    if not out:
        raise RuntimeError(
            "could not discover UPF metrics; export UPF_METRICS_URL=..."
        )
    return out.splitlines()[-1]


def fetch_metrics(url: str) -> str:
    return ssh(
        f"curl -fsS --max-time 8 {shell_quote(url)}",
        timeout=12,
    )


def parse_labels(text: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in LABEL_RE.finditer(text)}


def parse_slice_metrics(raw: str) -> list[dict[str, Any]]:
    rows = []
    for line in raw.splitlines():
        m = PROM_RE.match(line.strip())
        if not m:
            continue
        rows.append(
            {
                "metric": m.group(1),
                "labels": parse_labels(m.group(2)),
                "value": float(m.group(3)),
            }
        )
    return rows


def validate_exporter_k(raw: str, k: int) -> None:
    seen = set()
    for row in parse_slice_metrics(raw):
        if row["metric"] != "upf_slice_packets_total":
            continue
        labels = row["labels"]
        if labels.get("direction") == "uplink":
            seen.add((labels.get("slice"), labels.get("qfi")))

    expected = {(f"slice{i}", str(i)) for i in range(1, k + 1)}
    missing = expected - seen
    if missing:
        raise RuntimeError(
            f"exporter missing {len(missing)} expected slice/QFI pairs: "
            f"{sorted(missing)[:8]}"
        )


def metric_index(raw: str) -> dict[tuple[str, str, str], float]:
    idx: dict[tuple[str, str, str], float] = {}
    for row in parse_slice_metrics(raw):
        labels = row["labels"]
        if labels.get("direction") != "uplink":
            continue
        key = (
            row["metric"],
            labels.get("slice", ""),
            labels.get("qfi", ""),
        )
        idx[key] = idx.get(key, 0.0) + row["value"]
    return idx


def slice_deltas(
    before: str,
    after: str,
    k: int,
) -> dict[int, dict[str, Any]]:
    b = metric_index(before)
    a = metric_index(after)
    metric_names = {
        "packets": "upf_slice_packets_total",
        "bytes": "upf_slice_bytes_total",
        "drops": "upf_slice_dropped_packets_total",
    }

    out = {}
    for i in range(1, k + 1):
        row = {"slice_id": i, "slice": f"slice{i}", "qfi": i}
        for short, metric in metric_names.items():
            key = (metric, f"slice{i}", str(i))
            delta = a.get(key, 0.0) - b.get(key, 0.0)
            if delta < -1e-9:
                raise RuntimeError(f"counter decreased: {key}")
            row[f"upf_{short}"] = int(round(delta))
        out[i] = row
    return out


def load_capacity_reference() -> dict[str, Any]:
    if not CAPACITY_REF.exists():
        raise RuntimeError(
            "capacity_reference.json not found. "
            "Run: python3 campaign_runner.py calibrate"
        )
    return read_json(CAPACITY_REF)


def aggregate_mbps(cfg: dict[str, Any]) -> float:
    if cfg.get("aggregate_mbps") is not None:
        return float(cfg["aggregate_mbps"])

    rho = cfg.get("capacity_fraction")
    if rho is None:
        raise RuntimeError(
            "No aggregate_mbps or capacity_fraction configured"
        )

    ref = load_capacity_reference()
    return float(ref["r_eff_mbps"]) * float(rho)


def run_trex(
    cfg: dict[str, Any],
    out: Path,
    duration: float,
    label: str,
    *,
    seed_offset: int = 0,
) -> dict[str, Any]:
    seed = int(cfg.get("traffic_seed", 851)) + int(seed_offset)

    cmd = [
        sys.executable,
        str(TREX),
        "--k", str(cfg["k"]),
        "--duration", str(duration),
        "--packet-size", str(cfg["packet_size"]),
        "--aggregate-mbps", str(aggregate_mbps(cfg)),
        "--weights-json", json.dumps(traffic_weights_for(cfg)),
        "--latency-total-pps", str(cfg.get("latency_total_pps", 2991)),
        "--traffic-model", str(cfg.get("traffic_model", "cbr")),
        "--seed", str(seed),
        "--poisson-sources", str(cfg.get("poisson_sources", 64)),
        "--on-ms", str(cfg.get("on_ms", 20.0)),
        "--off-ms", str(cfg.get("off_ms", 20.0)),
        "--out", str(out),
        "--label", label,
    ]

    p = run(
        cmd,
        env={"PYTHONPATH": str(TREX_PY)},
        timeout=max(60, duration + 90),
    )
    atomic_text(out.with_suffix(".log"), p.stdout)
    return read_json(out)


def remote_epoch() -> int:
    return int(ssh("date +%s", timeout=10).strip().splitlines()[-1])


def netdata_csv(chart: str, t0: int, t1: int) -> str:
    points = max(3, t1 - t0 + 3)
    url = (
        f"{NETDATA_BASE}/api/v1/data?chart={chart}"
        f"&after={t0}&before={t1}&points={points}"
        "&group=average&format=csv"
    )
    return ssh(
        f"curl -fsS --max-time 8 {shell_quote(url)}",
        timeout=15,
    )


def summarize_csv(chart: str, raw: str) -> list[dict[str, Any]]:
    rows = list(csv.DictReader(raw.splitlines()))
    if not rows:
        return []

    dimensions = [
        name for name in rows[0]
        if name and name.strip('"').lower()
        not in {"time", "timestamp", "datetime"}
    ]

    out = []
    for dimension in dimensions:
        values = []
        for row in rows:
            try:
                value = float(row[dimension])
                if math.isfinite(value):
                    values.append(value)
            except Exception:
                pass

        if values:
            out.append(
                {
                    "chart": chart,
                    "dimension": dimension.strip('"'),
                    "n": len(values),
                    "mean": statistics.mean(values),
                    "median": statistics.median(values),
                    "p95": percentile(values, 95),
                    "max": max(values),
                }
            )
    return out


def collect_netdata(
    run_dir: Path,
    t0: int,
    t1: int,
) -> list[dict[str, Any]]:
    nd = run_dir / "netdata"
    nd.mkdir(exist_ok=True)
    summary = []

    for chart in NETDATA_CHARTS:
        try:
            raw = netdata_csv(chart, t0 - 1, t1 + 1)
            atomic_text(nd / f"{chart}.csv", raw)
            summary.extend(summarize_csv(chart, raw))
        except Exception as exc:
            atomic_text(
                nd / f"{chart}.error.txt",
                repr(exc) + "\n",
            )

    write_rows(run_dir / "netdata_summary.csv", summary)
    return summary


def tas_class(status: dict[str, Any], i: int) -> dict[str, Any]:
    for row in status.get("classes", []):
        if int(row.get("qfi", -1)) == i:
            return row
    return {}


def make_slice_rows(
    run_id: str,
    cfg: dict[str, Any],
    trex: dict[str, Any],
    upf: dict[int, dict[str, Any]],
    status: dict[str, Any],
) -> list[dict[str, Any]]:
    trex_map = {int(row["slice_id"]): row for row in trex.get("slices", [])}
    schedule = make_schedule(cfg)
    sched_by_qfi = {int(row["qfi"]): row for row in schedule.get("classes", [])}
    rows = []
    for i in range(1, int(cfg["k"]) + 1):
        tr = trex_map.get(i, {})
        tc = tas_class(status, i)
        sc = sched_by_qfi.get(i, {})
        released = int(tc.get("released", 0) or 0)
        released_late = int(tc.get("released_late", 0) or 0)
        dropped_late = int(tc.get("dropped_late", 0) or 0)
        hold_sum = int(tc.get("hold_ns_sum", 0) or 0)
        hold_max_us = float(tc.get("hold_ns_max", 0) or 0) / 1000.0
        deadline_samples = released + dropped_late
        deadline_misses = released_late + dropped_late
        deadline_us = float(sc.get("max_hold_ns", 0) or 0) / 1000.0
        window_ns = int(sc.get("window_end_ns", 0) or 0) - int(sc.get("window_start_ns", 0) or 0)
        window_us = window_ns / 1000.0
        closed_interval_us = (int(schedule["hyperperiod_ns"]) - window_ns) / 1000.0
        rows.append({
            "run_id": run_id, "slice": f"slice{i}", "qfi": i,
            "traffic_model": cfg.get("traffic_model", "cbr"),
            "target_mbps": tr.get("target_mbps"), "target_pps": tr.get("target_pps"),
            "bulk_tx_packets_expected": tr.get("bulk_tx_packets_expected"),
            "bulk_tx_packets": tr.get("bulk_tx_packets"), "bulk_rx_packets": tr.get("bulk_rx_packets"),
            "latency_tx_packets": tr.get("latency_tx_packets"), "latency_rx_packets": tr.get("latency_rx_packets"),
            "latency_avg_us": tr.get("latency_avg_us"), "latency_min_us": tr.get("latency_min_us"),
            "latency_max_us": tr.get("latency_max_us"), "latency_jitter_us": tr.get("latency_jitter_us"),
            "latency_dropped": tr.get("latency_dropped"),
            "upf_packets": upf[i]["upf_packets"], "upf_bytes": upf[i]["upf_bytes"], "upf_drops": upf[i]["upf_drops"],
            "tas_enqueued": int(tc.get("enqueued", 0) or 0), "tas_released": released,
            "tas_released_late": released_late, "tas_dropped_full": int(tc.get("dropped_full", 0) or 0),
            "tas_dropped_late": dropped_late, "tas_peak_occupancy": int(tc.get("peak_occupancy", 0) or 0),
            "tas_hold_mean_us": (hold_sum / deadline_samples / 1000.0 if deadline_samples else None),
            "tas_hold_max_us": hold_max_us, "gate_window_us": window_us,
            "closed_interval_us": closed_interval_us, "scheduler_deadline_us": deadline_us,
            "deadline_samples": deadline_samples, "deadline_misses": deadline_misses,
            "deadline_miss_ratio": (deadline_misses / deadline_samples if deadline_samples else None),
            "deadline_margin_us": (deadline_us - hold_max_us if deadline_samples else None),
            "deadline_all_met": int(deadline_misses == 0),
        })
    return rows



def validate_cross_layer_smoke(
    slice_rows: list[dict[str, Any]],
    k: int,
) -> dict[str, Any]:
    """
    Strict smoke validation.

    A K smoke is considered a real end-to-end PASS only when every expected
    class is visible and carries traffic through all layers that must be
    available for the scientific campaign:
      - UPF per-slice counter
      - TasQueue release counter
      - native TRex latency TX/RX

    We deliberately do not require bulk_rx_packets because the regular STL
    flow-stat tag may not survive GTP-U decapsulation. Native latency is the
    validated end-to-end receiver-side path.
    """
    checks: list[dict[str, Any]] = []
    by_qfi = {int(row["qfi"]): row for row in slice_rows}

    for i in range(1, k + 1):
        row = by_qfi.get(i)
        if row is None:
            checks.append(
                {
                    "qfi": i,
                    "ok": False,
                    "reason": "missing slice row",
                }
            )
            continue

        upf_packets = int(row.get("upf_packets") or 0)
        tas_released = int(row.get("tas_released") or 0)
        latency_tx = int(row.get("latency_tx_packets") or 0)
        latency_rx = int(row.get("latency_rx_packets") or 0)

        reasons = []
        if upf_packets <= 0:
            reasons.append("upf_packets=0")
        if tas_released <= 0:
            reasons.append("tas_released=0")
        if latency_tx <= 0:
            reasons.append("latency_tx_packets=0")
        if latency_rx <= 0:
            reasons.append("latency_rx_packets=0")

        checks.append(
            {
                "qfi": i,
                "slice": f"slice{i}",
                "upf_packets": upf_packets,
                "tas_released": tas_released,
                "latency_tx_packets": latency_tx,
                "latency_rx_packets": latency_rx,
                "ok": not reasons,
                "reason": "; ".join(reasons),
            }
        )

    ok = len(checks) == k and all(item["ok"] for item in checks)
    result = {
        "k": k,
        "expected_qfis": list(range(1, k + 1)),
        "checks": checks,
        "ok": ok,
    }

    if not ok:
        failures = [
            f"QFI{item['qfi']}: {item['reason']}"
            for item in checks
            if not item["ok"]
        ]
        raise RuntimeError(
            "cross-layer smoke validation failed: " + " | ".join(failures)
        )

    return result


def find_netdata(
    summary: list[dict[str, Any]],
    chart: str,
    dimension: str,
    stat: str,
) -> Any:
    for row in summary:
        if row["chart"] == chart and row["dimension"] == dimension:
            return row.get(stat)
    return None


def make_run_summary(
    run_id: str,
    campaign: str,
    item: dict[str, Any],
    cfg: dict[str, Any],
    trex: dict[str, Any],
    slice_rows: list[dict[str, Any]],
    status: dict[str, Any],
    netdata_summary: list[dict[str, Any]],
) -> dict[str, Any]:
    seen = int(status.get("packets_seen", 0) or 0)
    released = int(status.get("packets_released", 0) or 0)
    process_cycles = int(status.get("process_cycles", 0) or 0)
    task_cycles = int(status.get("task_cycles", 0) or 0)

    port_stats = trex.get("port_stats", {}) or {}
    tx_packets = int(port_stats.get("tx_opackets", 0) or 0)
    rx_packets = int(port_stats.get("rx_ipackets", 0) or 0)
    loss_ratio = (
        max(0.0, (tx_packets - rx_packets) / tx_packets)
        if tx_packets else None
    )
    upf_drops_total = sum(
        int(row.get("upf_drops", 0) or 0)
        for row in slice_rows
    )
    deadline_samples_total = sum(int(row.get("deadline_samples", 0) or 0) for row in slice_rows)
    deadline_misses_total = sum(int(row.get("deadline_misses", 0) or 0) for row in slice_rows)
    deadline_miss_ratio = (deadline_misses_total / deadline_samples_total if deadline_samples_total else None)
    margins = [float(row["deadline_margin_us"]) for row in slice_rows if row.get("deadline_margin_us") is not None]
    e2e_max_values = [float(row["latency_max_us"]) for row in slice_rows if row.get("latency_max_us") is not None]
    e2e_jitter_values = [float(row["latency_jitter_us"]) for row in slice_rows if row.get("latency_jitter_us") is not None]

    return {
        "run_id": run_id,
        "campaign": campaign,
        "plan_index": item["index"],
        "repetition": item["repetition"],
        "label": item["label"],
        "mode": cfg["mode"],
        "k": cfg["k"],
        "hyperperiod_us": cfg["hyperperiod_us"],
        "queue_size": cfg["queue_size"],
        "packet_size": cfg["packet_size"],
        "capacity_fraction": cfg.get("capacity_fraction"),
        "aggregate_mbps": aggregate_mbps(cfg),
        "traffic_model": cfg.get("traffic_model", "cbr"),
        "traffic_seed": cfg.get("traffic_seed"),
        "mbr_kbps_per_slice": cfg.get("mbr_kbps_per_slice"),
        "trex_tx_packets": tx_packets,
        "trex_rx_packets": rx_packets,
        "trex_packet_loss_ratio": loss_ratio,
        "upf_drops_total": upf_drops_total,
        "deadline_policy": cfg.get("deadline_policy"),
        "deadline_guard_us": cfg.get("deadline_guard_us", 0),
        "deadline_samples_total": deadline_samples_total,
        "deadline_misses_total": deadline_misses_total,
        "deadline_miss_ratio": deadline_miss_ratio,
        "deadline_all_met": int(deadline_misses_total == 0),
        "deadline_worst_margin_us": min(margins) if margins else None,
        "e2e_latency_max_us": max(e2e_max_values) if e2e_max_values else None,
        "e2e_jitter_mean_us": (sum(e2e_jitter_values) / len(e2e_jitter_values)) if e2e_jitter_values else None,
        "active_classes": status.get("active_classes"),
        "tas_packets_seen": seen,
        "tas_packets_released": released,
        "tas_queue_full_drops": int(status.get("queue_full_drops", 0) or 0),
        "tas_late_drops": int(status.get("late_drops", 0) or 0),
        "tas_late_releases": int(status.get("late_releases", 0) or 0),
        "process_cycles_per_packet": (
            process_cycles / seen if seen else None
        ),
        "task_cycles_per_released_packet": (
            task_cycles / released if released else None
        ),
        "bess_cpu_used_mean": find_netdata(
            netdata_summary,
            "cgroup_bess.cpu_limit",
            "used",
            "mean",
        ),
        "bess_cpu_used_p95": find_netdata(
            netdata_summary,
            "cgroup_bess.cpu_limit",
            "used",
            "p95",
        ),
        "bess_cpu_used_max": find_netdata(
            netdata_summary,
            "cgroup_bess.cpu_limit",
            "used",
            "max",
        ),
    }


def execute_item(
    campaign_dir: Path,
    campaign: str,
    item: dict[str, Any],
    metrics_url: str,
    attempt: int,
) -> bool:
    cfg = dict(item["config"])
    k = int(cfg["k"])
    validate_k(k)

    cfg["traffic_seed"] = (
        int(cfg.get("random_seed", 851))
        + int(item.get("repetition", 0))
    )

    run_id = (
        f"{item['index']:04d}_rep{item['repetition']:02d}_{item['label']}"
    ).replace("/", "_")

    base = f"{run_id}_attempt{attempt}"
    run_dir = campaign_dir / "runs" / f"{base}.running"
    run_dir.mkdir(parents=True)
    atomic_json(run_dir / "config.json", cfg)

    try:
        log(
            f"RUN {item['index']} {item['label']}: "
            f"recriando PFCP K={k}",
            campaign_dir,
        )

        recreate_pfcp(
            k,
            run_dir,
            int(cfg.get("mbr_kbps_per_slice", 10000000)),
        )
        configure_tas(cfg, run_dir)

        initial = fetch_metrics(metrics_url)
        validate_exporter_k(initial, k)
        atomic_text(run_dir / "upf_after_pfcp.prom", initial)

        run_trex(
            cfg,
            run_dir / "trex_warmup.json",
            float(cfg.get("warmup_s", 5)),
            run_id + "-warmup",
            seed_offset=100000,
        )

        time.sleep(float(cfg.get("settle_s", 2)))
        reset_tas()

        before = fetch_metrics(metrics_url)
        validate_exporter_k(before, k)
        atomic_text(run_dir / "upf_before.prom", before)

        t0 = remote_epoch()
        atomic_json(
            run_dir / "window_start.json",
            {"upf_epoch": t0, "utc": now_iso()},
        )

        trex = run_trex(
            cfg,
            run_dir / "trex.json",
            float(cfg["duration_s"]),
            run_id,
        )

        t1 = remote_epoch()
        atomic_json(
            run_dir / "window_end.json",
            {"upf_epoch": t1, "utc": now_iso()},
        )

        after = fetch_metrics(metrics_url)
        atomic_text(run_dir / "upf_after.prom", after)

        status = remote_bess("get_status")
        atomic_json(run_dir / "tas_status.json", status)

        if int(status.get("active_classes", -1)) != k:
            raise RuntimeError(
                f"TasQueue active_classes={status.get('active_classes')} "
                f"expected={k}"
            )

        netdata_summary = collect_netdata(run_dir, t0, t1)
        upf = slice_deltas(before, after, k)
        atomic_json(run_dir / "upf_delta.json", upf)

        slice_rows = make_slice_rows(
            run_id,
            cfg,
            trex,
            upf,
            status,
        )
        write_rows(run_dir / "slices.csv", slice_rows)
        atomic_json(run_dir / "slices.json", slice_rows)

        if campaign == "smoke_k":
            smoke_validation = validate_cross_layer_smoke(slice_rows, k)
            atomic_json(
                run_dir / "smoke_validation.json",
                smoke_validation,
            )

        summary = make_run_summary(
            run_id,
            campaign,
            item,
            cfg,
            trex,
            slice_rows,
            status,
            netdata_summary,
        )
        write_rows(run_dir / "summary.csv", [summary])
        atomic_json(run_dir / "summary.json", summary)

        done = run_dir.with_name(f"{base}.done")
        os.replace(run_dir, done)

        append_rows(campaign_dir / "runs.csv", [summary])
        append_rows(campaign_dir / "slices.csv", slice_rows)
        append_rows(
            campaign_dir / "netdata_summary.csv",
            [
                {
                    "run_id": run_id,
                    "campaign": campaign,
                    "repetition": item["repetition"],
                    "label": item["label"],
                    **row,
                }
                for row in netdata_summary
            ],
        )

        log(f"RUN {item['index']}: DONE", campaign_dir)
        return True

    except Exception as exc:
        atomic_text(run_dir / "ERROR.txt", repr(exc) + "\n")
        failed = run_dir.with_name(f"{base}.failed")
        os.replace(run_dir, failed)
        log(
            f"RUN {item['index']}: FAILED {exc!r}",
            campaign_dir,
        )
        return False


def completed(campaign_dir: Path) -> set[int]:
    out = set()
    for path in (campaign_dir / "runs").glob("*.done"):
        match = re.match(r"^(\d{4})_", path.name)
        if match:
            out.add(int(match.group(1)))
    return out


def save_state(
    campaign_dir: Path,
    state: dict[str, Any],
) -> None:
    state["updated_at"] = now_iso()
    atomic_json(campaign_dir / "state.json", state)


def run_campaign_dir(campaign_dir: Path) -> None:
    meta = read_json(campaign_dir / "campaign.json")
    plan = read_json(campaign_dir / "plan.json")
    campaign = meta["campaign"]

    metrics_url = meta.get("metrics_url") or discover_metrics_url()
    meta["metrics_url"] = metrics_url
    atomic_json(campaign_dir / "campaign.json", meta)

    done = completed(campaign_dir)
    state = read_json(campaign_dir / "state.json")
    state["status"] = "running"
    state["completed"] = len(done)
    save_state(campaign_dir, state)

    for item in plan:
        if int(item["index"]) in done:
            continue

        state["current_index"] = item["index"]
        state["current_label"] = item["label"]
        state["current_repetition"] = item["repetition"]
        save_state(campaign_dir, state)

        ok = False
        for attempt in (1, 2):
            ok = execute_item(
                campaign_dir,
                campaign,
                item,
                metrics_url,
                attempt,
            )
            if ok:
                break
            time.sleep(3)

        if ok:
            state["completed"] += 1
        else:
            state["failed"] = int(state.get("failed", 0)) + 1

        save_state(campaign_dir, state)
        time.sleep(float(meta.get("cooldown_s", 3)))

    try:
        run([str(STOP_DYNAMIC)], check=False, timeout=60)
    except Exception:
        pass

    state["status"] = "finished"
    state["current_index"] = None
    state["current_label"] = None
    state["current_repetition"] = None
    state["finished_at"] = now_iso()
    save_state(campaign_dir, state)


def create_campaign(name: str) -> Path:
    treatments = expand_campaign(name)
    all_cfg = config_file()
    seed = int(all_cfg["defaults"].get("random_seed", 851))
    plan = build_plan(name, treatments, seed)

    campaign_dir = RESULTS_ROOT / f"{name}_{stamp()}"
    (campaign_dir / "runs").mkdir(parents=True)

    atomic_json(
        campaign_dir / "campaign.json",
        {
            "campaign": name,
            "created_at": now_iso(),
            "repetitions": REPETITIONS,
            "treatments": len(treatments),
            "total_runs": len(plan),
            "cooldown_s": all_cfg["defaults"].get("cooldown_s", 3),
            "metrics_url": None,
        },
    )
    atomic_json(campaign_dir / "plan.json", plan)
    atomic_json(
        campaign_dir / "state.json",
        {
            "campaign": name,
            "status": "created",
            "total_runs": len(plan),
            "completed": 0,
            "failed": 0,
            "current_index": None,
            "current_label": None,
            "current_repetition": None,
            "created_at": now_iso(),
        },
    )

    return campaign_dir


def newest_campaign() -> Path | None:
    if not RESULTS_ROOT.exists():
        return None
    choices = [
        path
        for path in RESULTS_ROOT.iterdir()
        if path.is_dir() and (path / "state.json").exists()
    ]
    return (
        max(choices, key=lambda path: path.stat().st_mtime)
        if choices else None
    )


def print_status(path: Path) -> None:
    state = read_json(path / "state.json")
    total = int(state["total_runs"])
    done = int(state["completed"])
    failed = int(state["failed"])
    accounted = done + failed
    percentage = 100 * accounted / total if total else 0

    print(f"Campaign : {state['campaign']}")
    print(f"Directory: {path}")
    print(f"Status   : {state['status']}")
    print(
        f"Progress : {accounted}/{total} ({percentage:.1f}%) | "
        f"done={done} failed={failed}"
    )

    if state.get("current_index") is None:
        print("Current  : -")
    else:
        print(
            f"Current  : #{state['current_index']} "
            f"rep={state['current_repetition']} "
            f"{state['current_label']}"
        )

    print(f"Updated  : {state.get('updated_at', '-')}")


def find_done_dir(
    campaign_dir: Path,
    plan_index: int,
) -> Path:
    prefix = f"{plan_index:04d}_"
    matches = sorted(
        [
            path
            for path in (campaign_dir / "runs").glob("*.done")
            if path.name.startswith(prefix)
        ],
        key=lambda p: p.stat().st_mtime,
    )
    if not matches:
        raise RuntimeError(
            f"no completed directory for plan index {plan_index}"
        )
    return matches[-1]


def calibration_result_from_done(
    done_dir: Path,
    loss_threshold: float,
) -> dict[str, Any]:
    trex = read_json(done_dir / "trex.json")
    with (done_dir / "slices.csv").open(
        "r", encoding="utf-8", newline=""
    ) as f:
        slices = list(csv.DictReader(f))

    ports = trex.get("port_stats", {}) or {}
    tx = int(ports.get("tx_opackets", 0) or 0)
    rx = int(ports.get("rx_ipackets", 0) or 0)
    loss = (
        max(0.0, (tx - rx) / tx)
        if tx else 1.0
    )

    upf_drops = sum(
        int(row.get("upf_drops", 0) or 0)
        for row in slices
    )
    all_latency_visible = all(
        int(row.get("latency_rx_packets", 0) or 0) > 0
        for row in slices
    )

    good = (
        tx > 0
        and loss <= loss_threshold
        and upf_drops == 0
        and all_latency_visible
    )

    return {
        "tx_packets": tx,
        "rx_packets": rx,
        "loss_ratio": loss,
        "upf_drops": upf_drops,
        "all_latency_visible": all_latency_visible,
        "good": good,
    }


def calibrate_capacity() -> None:
    all_cfg = config_file()
    defaults = dict(all_cfg["defaults"])
    cal = dict(all_cfg["calibration"])

    RESULTS_ROOT.mkdir(parents=True, exist_ok=True)

    cal_dir = RESULTS_ROOT / f"capacity_calibration_{stamp()}"
    (cal_dir / "runs").mkdir(parents=True)

    metrics_url = discover_metrics_url()
    loss_threshold = float(cal.get("loss_threshold", 0.001))

    observations: list[dict[str, Any]] = []
    next_index = 0

    def test_rate(rate_mbps: float) -> bool:
        nonlocal next_index
        next_index += 1

        cfg = dict(defaults)
        cfg.update(
            {
                "k": int(cal.get("k", 3)),
                "mode": str(cal.get("mode", "passthrough")),
                "packet_size": int(cal.get("packet_size", 512)),
                "duration_s": float(cal.get("duration_s", 8)),
                "warmup_s": float(cal.get("warmup_s", 2)),
                "aggregate_mbps": float(rate_mbps),
                "capacity_fraction": None,
                "traffic_model": "cbr",
                "gate_weights": "equal",
                "traffic_weights": "equal",
            }
        )

        item = {
            "index": next_index,
            "repetition": 0,
            "label": (
                f"capacity-{rate_mbps:.1f}Mbps".replace(".", "p")
            ),
            "config": cfg,
        }

        log(
            f"CALIBRATION rate={rate_mbps:.1f} Mbps",
            cal_dir,
        )

        ok = execute_item(
            cal_dir,
            "capacity_calibration",
            item,
            metrics_url,
            1,
        )

        if not ok:
            observations.append(
                {
                    "rate_mbps": float(rate_mbps),
                    "good": False,
                    "runner_failed": True,
                }
            )
            return False

        done_dir = find_done_dir(cal_dir, next_index)
        result = calibration_result_from_done(
            done_dir, loss_threshold
        )
        result["rate_mbps"] = float(rate_mbps)
        result["runner_failed"] = False
        observations.append(result)

        log(
            "CALIBRATION "
            f"{rate_mbps:.1f} Mbps -> "
            f"{'GOOD' if result['good'] else 'LOSSY'} "
            f"loss={result['loss_ratio']:.6f}",
            cal_dir,
        )

        return bool(result["good"])

    lower = None
    upper = None

    for rate in cal["coarse_rates_mbps"]:
        rate = float(rate)
        if test_rate(rate):
            lower = rate
        else:
            upper = rate
            break

    if lower is None:
        raise RuntimeError(
            "capacity calibration found no lossless operating point"
        )

    if upper is not None:
        for _ in range(int(cal.get("binary_refinements", 4))):
            if abs(upper - lower) < 1.0:
                break
            mid = round((lower + upper) / 2.0, 1)
            if test_rate(mid):
                lower = mid
            else:
                upper = mid

    reference = {
        "created_at": now_iso(),
        "r_eff_mbps": float(lower),
        "loss_threshold": loss_threshold,
        "upper_lossy_mbps": upper,
        "packet_size": int(cal.get("packet_size", 512)),
        "mode": str(cal.get("mode", "passthrough")),
        "k": int(cal.get("k", 3)),
        "mbr_kbps_per_slice": int(
            defaults.get("mbr_kbps_per_slice", 10000000)
        ),
        "calibration_directory": str(cal_dir),
        "observations": observations,
    }

    atomic_json(cal_dir / "capacity_reference.json", reference)
    atomic_json(CAPACITY_REF, reference)

    print()
    print(f"R_eff = {reference['r_eff_mbps']:.1f} Mbps")
    print(f"Reference saved: {CAPACITY_REF}")




def assert_isolated_results_root() -> None:
    expected = REPO / "results" / "tas_upf_deadline_campaign_v1"
    if RESULTS_ROOT.resolve() != expected.resolve():
        raise RuntimeError(f"unsafe RESULTS_ROOT: {RESULTS_ROOT}")
    if RESULTS_ROOT.resolve() == LEGACY_RESULTS_ROOT.resolve():
        raise RuntimeError("deadline campaign must never write into V4 results")


def check() -> None:
    assert_isolated_results_root()
    for path in [
        CAMPAIGNS,
        TREX,
        START_DYNAMIC,
        STOP_DYNAMIC,
        SSH_KEY,
        TREX_PY,
    ]:
        if not path.exists():
            raise SystemExit(f"missing: {path}")

    ssh("hostname; sudo docker ps --format '{{.Names}}'", timeout=15)
    ssh(
        f"curl -fsS {NETDATA_BASE}/api/v1/info >/dev/null",
        timeout=10,
    )

    url = discover_metrics_url()
    print(f"[OK] UPF metrics: {url}")

    run(
        [sys.executable, str(TREX), "--check"],
        env={"PYTHONPATH": str(TREX_PY)},
        timeout=15,
    )
    print("[OK] preflight")
    if CAPACITY_REF.exists():
        ref = read_json(CAPACITY_REF)
        print(
            "[OK] capacity reference: "
            + f"R_eff={float(ref['r_eff_mbps']):.1f} Mbps"
        )
    else:
        raise SystemExit(f"missing frozen capacity reference: {CAPACITY_REF}")


def smoke_k(k: int) -> None:
    validate_k(k)

    cfg = dict(config_file()["defaults"])
    cfg.update(
        {
            "k": k,
            "hyperperiod_us": 2016 if k > 3 else 1000,
            "aggregate_mbps": 300.0,
            "capacity_fraction": None,
            "traffic_model": "cbr",
            "duration_s": 8,
            "warmup_s": 2,
            "gate_weights": "equal",
            "traffic_weights": "equal",
        }
    )

    smoke_dir = RESULTS_ROOT / f"smoke_k{k}_{stamp()}"
    (smoke_dir / "runs").mkdir(parents=True)

    item = {
        "index": 1,
        "repetition": 0,
        "label": f"smoke-K-{k}",
        "config": cfg,
    }

    metrics_url = discover_metrics_url()
    ok = execute_item(
        smoke_dir,
        "smoke_k",
        item,
        metrics_url,
        1,
    )

    print(f"SMOKE K={k}: {'PASS' if ok else 'FAIL'}")
    print(f"Results: {smoke_dir}")

    if not ok:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list")
    sub.add_parser("check")

    p_run = sub.add_parser("run")
    p_run.add_argument("campaign")

    p_resume = sub.add_parser("resume")
    p_resume.add_argument("campaign_dir")

    p_status = sub.add_parser("status")
    p_status.add_argument("campaign_dir", nargs="?")

    p_smoke = sub.add_parser("smoke-k")
    p_smoke.add_argument("k", type=int)

    args = parser.parse_args()

    if args.cmd == "list":
        for name in config_file()["campaigns"]:
            n = len(expand_campaign(name))
            print(
                f"{name:<18} {n} treatments x {REPETITIONS} "
                f"= {n * REPETITIONS} runs"
            )
        return

    if args.cmd == "check":
        check()
        return

    if args.cmd == "smoke-k":
        check()
        RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
        smoke_k(args.k)
        return

    if args.cmd == "run":
        check()
        RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
        campaign_dir = create_campaign(args.campaign)
        print(f"Campaign directory: {campaign_dir}")
        run_campaign_dir(campaign_dir)
        return

    if args.cmd == "resume":
        check()
        run_campaign_dir(
            Path(args.campaign_dir).expanduser().resolve()
        )
        return

    if args.cmd == "status":
        campaign_dir = (
            Path(args.campaign_dir).expanduser().resolve()
            if args.campaign_dir
            else newest_campaign()
        )
        if campaign_dir is None:
            raise SystemExit("no campaign found")
        print_status(campaign_dir)


if __name__ == "__main__":
    main()
