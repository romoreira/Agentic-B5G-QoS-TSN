#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
LAB_DIR="${LAB_DIR:-$REPO/pfcpsim-trex-lab}"
STATE_FILE="${STATE_FILE:-$LAB_DIR/.active_dynamic_k}"

# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

K="${1:-}"

if [[ -z "$K" && -f "$STATE_FILE" ]]; then
    K="$(tr -dc '0-9' < "$STATE_FILE")"
fi

# Compatibilidade com o setup legado atual.
K="${K:-3}"

if ! [[ "$K" =~ ^[0-9]+$ ]] || (( K < 0 || K > 63 )); then
    echo "[ERRO] K inválido: $K" >&2
    exit 2
fi

if ! sudo docker ps -a --format '{{.Names}}' | grep -qx pfcpsim; then
    rm -f "$STATE_FILE"
    echo "pfcpsim já está parado."
    exit 0
fi

ctl() {
    sudo docker exec pfcpsim \
        pfcpctl -s "localhost:${GRPC_PORT}" "$@"
}

base_id_for() {
    local i="$1"
    echo $((10 * (i - 1) + 1))
}

if [[ "$(sudo docker inspect -f '{{.State.Running}}' pfcpsim 2>/dev/null || true)" == true ]]; then
    if (( K > 0 )); then
        for i in $(seq "$K" -1 1); do
            base_id="$(base_id_for "$i")"
            ctl session delete --count 1 --baseID "$base_id" >/dev/null 2>&1 || true
        done
    fi
    ctl service disassociate >/dev/null 2>&1 || true
fi

sudo docker rm -f pfcpsim >/dev/null 2>&1 || true
rm -f "$STATE_FILE"

echo "Sessões dinâmicas removidas (K anterior=$K) e pfcpsim encerrado."
