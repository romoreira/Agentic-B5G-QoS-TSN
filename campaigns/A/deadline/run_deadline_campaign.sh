#!/usr/bin/env bash
set -Eeuo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)/results/tas_upf_deadline_campaign_v1"
mkdir -p "$ROOT"
LOG="$ROOT/deadline_master_$(date +%Y%m%d_%H%M%S).log"
export UPF_METRICS_URL="${UPF_METRICS_URL:-http://127.0.0.1:8080/metrics}"
exec > >(tee -a "$LOG") 2>&1
log(){ printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"; }
log "TAS-UPF DEADLINE / HARD-RT CAMPAIGN V1"
log "ISOLATED results root: $ROOT"
python3 campaign_runner.py check
python3 campaign_runner.py list
python3 campaign_runner.py smoke-k 3
for c in e2e_reference deadline_hyperperiod deadline_load deadline_traffic deadline_scalability; do
  log "START $c"
  python3 campaign_runner.py run "$c"
  log "DONE $c"
done
log "DEADLINE CAMPAIGN COMPLETE — 230 scientific runs"
