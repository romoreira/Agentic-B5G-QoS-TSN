#!/usr/bin/env bash
set -Eeuo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

RESULTS_ROOT="$(cd -- "$HERE/../../.." && pwd)/results/reviewer_campaigns_paper_v4"
MASTER_LOG="${RESULTS_ROOT}/paper_master_$(date +%Y%m%d_%H%M%S).log"

mkdir -p "$RESULTS_ROOT"

export UPF_METRICS_URL="${UPF_METRICS_URL:-http://127.0.0.1:8080/metrics}"

exec > >(tee -a "$MASTER_LOG") 2>&1

log() {
    printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"
}

latest_campaign_dir() {
    local name="$1"
    find "$RESULTS_ROOT" -maxdepth 1 -mindepth 1 -type d \
        -name "${name}_*" -printf '%T@ %p\n' 2>/dev/null \
        | sort -nr \
        | head -n 1 \
        | cut -d' ' -f2-
}

validate_finished_campaign() {
    local name="$1"
    local dir
    dir="$(latest_campaign_dir "$name")"

    if [[ -z "$dir" || ! -f "$dir/state.json" ]]; then
        echo "[ERRO] Não encontrei state.json de $name" >&2
        return 1
    fi

    python3 - "$dir/state.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    s = json.load(f)

total = int(s.get("total_runs", 0))
done = int(s.get("completed", 0))
failed = int(s.get("failed", 0))
status = s.get("status")

print(
    f"[CHECK] {s.get('campaign')}: "
    f"status={status} completed={done}/{total} failed={failed}"
)

if status != "finished" or failed != 0 or done != total:
    sys.exit(1)
PY
}

log "TAS-UPF PAPER CAMPAIGN V4"
log "Master log: $MASTER_LOG"

if ! grep -q "CAPACITY_REF" campaign_runner.py; then
    echo "[ERRO] campaign_runner.py não parece ser V4." >&2
    exit 2
fi

log "Preflight"
python3 campaign_runner.py check

for k in 16 32 63; do
    log "Infrastructure smoke K=$k"
    python3 campaign_runner.py smoke-k "$k"
done

log "Capacity calibration"
python3 campaign_runner.py calibrate

log "Capacity reference"
cat "$RESULTS_ROOT/capacity_reference.json"

CAMPAIGNS=(
    scheduler
    hyperperiod
    packet_size
    queue_size
    load
    scalability
    gate_allocation
    traffic_model
)

for campaign in "${CAMPAIGNS[@]}"; do
    log "Starting final campaign: $campaign"
    python3 campaign_runner.py run "$campaign"

    log "Validating final campaign: $campaign"
    validate_finished_campaign "$campaign"

    log "Campaign OK: $campaign"
done

log "PAPER CAMPAIGN FINISHED"
log "400 final scientific runs completed."
log "Master log: $MASTER_LOG"
