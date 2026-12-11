#!/usr/bin/env bash
# Revision campaign launcher (node-ue). Runs under nohup; survives SSH logout.
#
#   bash run_campaign.sh preflight          one short run per block, then report
#   bash run_campaign.sh start [--blocks B1_conformance,...] [--reps N]
#   bash run_campaign.sh resume DIR
#   bash run_campaign.sh status [DIR]       (default: newest campaign)
#   bash run_campaign.sh stop   [DIR]       graceful: finishes the current run
#   bash run_campaign.sh tail   [DIR]

set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
RES="$REPO/results/revision"
export PYTHONPATH="${TREX_PYTHON:-/opt/trex-current/automation/trex_control_plane/interactive}"
export FABRIC_TOPOLOGY_CONFIG="${FABRIC_TOPOLOGY_CONFIG:-$REPO/fabric-topology.env}"
PY="python3 $HERE/runner.py"

newest() { ls -dt "$RES"/*/ 2>/dev/null | head -1 | sed 's#/$##'; }

preflight_checks() {
  pgrep -f '_t-rex-64' >/dev/null || echo "TRex server not running: the runner will start it (--no-watchdog)" >&2
  ssh -i "${SSH_KEY:-$HOME/.ssh/tas_upf_campaign}" -o BatchMode=yes "${UPF_HOST:-ubuntu@10.30.30.1}" true \
    || { echo "SSH to node-upf failed" >&2; exit 1; }
  sudo -n true || { echo "passwordless sudo required" >&2; exit 1; }
  python3 -c "import trex.stl.api" || { echo "TRex python API not importable" >&2; exit 1; }
}

launch() {
  local dir="$1"
  if [[ -f "$dir/runner.pid" ]] && kill -0 "$(cat "$dir/runner.pid")" 2>/dev/null; then
    echo "runner already active (pid $(cat "$dir/runner.pid"))"; exit 1
  fi
  rm -f "$dir/STOP"
  nohup $PY run "$dir" >>"$dir/nohup.out" 2>&1 &
  echo "$!" > "$dir/runner.pid"
  echo "started pid $! -> $dir"
  echo "follow: bash $0 tail $dir"
}

cmd="${1:-status}"; shift || true
case "$cmd" in
  preflight)
    preflight_checks
    dir="$($PY preflight "$@" | head -1)"
    launch "$dir" ;;
  start)
    preflight_checks
    dir="$($PY plan "$@" | head -1)"
    launch "$dir" ;;
  resume)
    preflight_checks
    launch "${1:?DIR}" ;;
  status)
    $PY status "${1:-$(newest)}" ;;
  stop)
    d="${1:-$(newest)}"; touch "$d/STOP"; echo "STOP requested for $d (current run will finish)" ;;
  tail)
    tail -f "${1:-$(newest)}/master.log" ;;
  *) sed -n '2,10p' "$0"; exit 2 ;;
esac
