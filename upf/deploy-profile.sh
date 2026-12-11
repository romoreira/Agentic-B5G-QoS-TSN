#!/usr/bin/env bash
# Redeploy the UPF in one of the campaign profiles. Run on node-upf.
#
#   bash upf/deploy-profile.sh tas         v3 trace image, 1 Gb/s slice policer
#   bash upf/deploy-profile.sh tas-nopol   v3 trace image, slice policer at 100 Gb/s
#   bash upf/deploy-profile.sh stock       stock OMEC pipeline (no TasQueue), 1 Gb/s policer
#
# Environment overrides: TAS_IMAGE, STOCK_IMAGE, FABRIC_TOPOLOGY_CONFIG,
# NOPOL_BPS. Prints one JSON line with the effective configuration at the end.
# PFCP sessions must be recreated on node-ue afterwards.

set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

profile="${1:?usage: deploy-profile.sh tas|tas-nopol|stock}"
TAS_IMAGE="${TAS_IMAGE:-moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5}"
STOCK_IMAGE="${STOCK_IMAGE:-moreirar/upf-bess:2.4.4-slice-metrics-mlx5}"
NOPOL_BPS="${NOPOL_BPS:-100000000000}"
export FABRIC_TOPOLOGY_CONFIG="${FABRIC_TOPOLOGY_CONFIG:-$ROOT/fabric-topology.env}"
export WORKDIR="${WORKDIR:-$ROOT/.runtime/upf}"
export START_UPF=1
mkdir -p "$WORKDIR"

case "$profile" in
  tas)
    export MLX5_BESS_IMAGE="$TAS_IMAGE" SLICE_N6_BPS=1000000000 SLICE_N3_BPS=1000000000
    bash ./prepare-upf.sh >"$WORKDIR/deploy-$profile.log" 2>&1
    ;;
  tas-nopol)
    export MLX5_BESS_IMAGE="$TAS_IMAGE" SLICE_N6_BPS="$NOPOL_BPS" SLICE_N3_BPS="$NOPOL_BPS"
    bash ./prepare-upf.sh >"$WORKDIR/deploy-$profile.log" 2>&1
    ;;
  stock)
    export MLX5_BESS_IMAGE="$STOCK_IMAGE" SLICE_N6_BPS=1000000000 SLICE_N3_BPS=1000000000
    mkdir -p "$WORKDIR"
    bash ./upf/setup-upf.sh >"$WORKDIR/deploy-$profile.log" 2>&1
    ;;
  *) echo "unknown profile $profile" >&2; exit 2 ;;
esac

image="$(sudo -n docker inspect bess --format '{{.Config.Image}} {{.Image}}')"
policer="$(grep -A5 slice_rate_limit_config "$WORKDIR/config/upf.jsonc" 2>/dev/null | tr -d ' \n' || true)"
tas=0
sudo -n docker exec bess bessctl show module tasQueue >/dev/null 2>&1 && tas=1
printf '{"profile":"%s","image":"%s","tasqueue":%s,"policer":"%s"}\n' \
  "$profile" "$image" "$tas" "${policer//\"/\'}"
