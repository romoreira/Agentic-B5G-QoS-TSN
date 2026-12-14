#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOPOLOGY_FILE="${FABRIC_TOPOLOGY_CONFIG:-$ROOT_DIR/fabric-topology.env}"
[[ -f "$TOPOLOGY_FILE" ]] || {
  echo "[ERROR] Missing topology file: $TOPOLOGY_FILE" >&2
  exit 1
}

export FABRIC_TOPOLOGY_CONFIG="$TOPOLOGY_FILE"
export WORKDIR="${WORKDIR:-$ROOT_DIR/.runtime/upf}"
export MLX5_BESS_IMAGE="${MLX5_BESS_IMAGE:-moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5}"
export PFCP_IMAGE="${PFCP_IMAGE:-moreirar/upf-pfcp:2.4.4-tas-slice-metrics}"
export START_UPF="${START_UPF:-1}"

chmod +x "$ROOT_DIR/upf/setup-upf.sh" "$ROOT_DIR/upf/configure-tas.sh"

"$ROOT_DIR/upf/setup-upf.sh"
"$ROOT_DIR/upf/configure-tas.sh" tas

echo
echo "UPF/TAS side ready."
echo "BESS image: $MLX5_BESS_IMAGE"
echo "PFCP image: $PFCP_IMAGE"
echo "TAS mode: enabled with QFI 1/2/3 schedule"
