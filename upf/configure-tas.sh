#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

# Configure the validated three-class TAS schedule on the running BESS instance.
# This script is intentionally runtime-only: the TasQueue module is already
# compiled into the Docker image used by upf/setup-upf.sh.

MODE="${1:-tas}"

case "$MODE" in
  tas) MODE_VALUE=3 ;;
  passthrough) MODE_VALUE=0 ;;
  drain) MODE_VALUE=1 ;;
  strict) MODE_VALUE=2 ;;
  *)
    echo "Usage: $0 {tas|passthrough|drain|strict}" >&2
    exit 2
    ;;
esac

if ! sudo docker ps --format '{{.Names}}' | grep -qx bess; then
  echo "[ERROR] BESS container is not running." >&2
  exit 1
fi

if [[ "$MODE" == "tas" ]]; then
  echo "[TAS] Installing validated three-class schedule..."
  sudo docker exec -i bess python3 - <<'PY'
import sys
sys.path.insert(0, "/opt/bess")
from pybess.bess import BESS

b = BESS()
b.connect()
arg = {
    "hyperperiod_ns": 1_000_000,
    "slot_ns": 1_000,
    "phase_offset_ns": 0,
    "classes": [
        {
            "class_id": 1,
            "qfi": 1,
            "enabled": True,
            "best_effort": False,
            "window_start_ns": 0,
            "window_end_ns": 333_000,
            "max_hold_ns": 2_000_000,
            "priority": 0,
            "queue_size": 4096,
        },
        {
            "class_id": 2,
            "qfi": 2,
            "enabled": True,
            "best_effort": False,
            "window_start_ns": 333_000,
            "window_end_ns": 666_000,
            "max_hold_ns": 2_000_000,
            "priority": 1,
            "queue_size": 4096,
        },
        {
            "class_id": 3,
            "qfi": 3,
            "enabled": True,
            "best_effort": False,
            "window_start_ns": 666_000,
            "window_end_ns": 1_000_000,
            "max_hold_ns": 2_000_000,
            "priority": 2,
            "queue_size": 4096,
        },
    ],
}

b.pause_all()
try:
    print(b.run_module_command(
        "tasQueue", "set_schedule", "TasQueueCommandSetScheduleArg", arg
    ))
finally:
    b.resume_all()
PY
fi

echo "[TAS] Setting mode=$MODE ($MODE_VALUE)..."
sudo docker exec -i bess python3 - "$MODE_VALUE" <<'PY'
import sys
sys.path.insert(0, "/opt/bess")
from pybess.bess import BESS

mode = int(sys.argv[1])
b = BESS()
b.connect()
b.pause_all()
try:
    print(b.run_module_command(
        "tasQueue", "set_mode", "TasQueueCommandSetModeArg", {"mode": mode}
    ))
finally:
    b.resume_all()
PY

echo "[TAS] Resetting statistics..."
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue reset_stats EmptyArg

echo "[TAS] Current schedule:"
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_schedule EmptyArg

echo "[TAS] Current status:"
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
