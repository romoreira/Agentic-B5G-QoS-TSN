#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOPOLOGY_FILE="${FABRIC_TOPOLOGY_CONFIG:-$ROOT_DIR/fabric-topology.env}"
UPF_SNAPSHOT="$ROOT_DIR/upf/bess-upf/upf"

[[ -f "$TOPOLOGY_FILE" ]] || {
  echo "[ERROR] Missing topology file: $TOPOLOGY_FILE" >&2
  exit 1
}

# The branch contains a source snapshot under bess-upf/upf for provenance, but
# setup-upf.sh expects that directory to be either a real Git checkout or absent
# so it can clone the pinned OMEC UPF commit. On a fresh clone the nested .git is
# intentionally not versioned, therefore remove only that disposable snapshot.
if [[ -d "$UPF_SNAPSHOT" && ! -d "$UPF_SNAPSHOT/.git" ]]; then
  echo "[UPF] Removing non-Git OMEC UPF snapshot before pinned checkout..."
  rm -rf "$UPF_SNAPSHOT"
fi

export FABRIC_TOPOLOGY_CONFIG="$TOPOLOGY_FILE"
export MLX5_BESS_IMAGE="${MLX5_BESS_IMAGE:-moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5}"
export PFCP_IMAGE="${PFCP_IMAGE:-moreirar/upf-pfcp:2.4.4-slice-metrics}"
export START_UPF="${START_UPF:-1}"

chmod +x "$ROOT_DIR/upf/setup-upf.sh" "$ROOT_DIR/upf/configure-tas.sh"

"$ROOT_DIR/upf/setup-upf.sh"
"$ROOT_DIR/upf/configure-tas.sh" tas

echo
echo "UPF/TAS side ready."
echo "BESS image: $MLX5_BESS_IMAGE"
echo "PFCP image: $PFCP_IMAGE"
echo "TAS mode: enabled with QFI 1/2/3 schedule"
