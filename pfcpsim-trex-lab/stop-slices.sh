#!/usr/bin/env bash
set -Eeuo pipefail

LAB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

if ! sudo docker ps -a --format '{{.Names}}' | grep -qx pfcpsim; then
    echo "pfcpsim já está parado."
    exit 0
fi

ctl() {
    sudo docker exec pfcpsim \
        pfcpctl -s "localhost:${GRPC_PORT}" "$@"
}

if [[ "$(sudo docker inspect -f '{{.State.Running}}' pfcpsim 2>/dev/null || true)" == true ]]; then
    ctl session delete --count 1 --baseID "$SLICE3_BASE_ID" >/dev/null 2>&1 || true
    ctl session delete --count 1 --baseID "$SLICE2_BASE_ID" >/dev/null 2>&1 || true
    ctl session delete --count 1 --baseID "$SLICE1_BASE_ID" >/dev/null 2>&1 || true
    ctl service disassociate >/dev/null 2>&1 || true
fi

sudo docker rm -f pfcpsim >/dev/null
echo "Sessões removidas e pfcpsim encerrado."
