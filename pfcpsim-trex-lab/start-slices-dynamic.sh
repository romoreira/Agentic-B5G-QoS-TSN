#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
LAB_DIR="${LAB_DIR:-$REPO/pfcpsim-trex-lab}"
STATE_FILE="${STATE_FILE:-$LAB_DIR/.active_dynamic_k}"

# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

K="${1:-3}"
MBR_KBPS="${MBR_KBPS:-${SLICE1_MBR_KBPS:-1000000}}"

if ! [[ "$K" =~ ^[0-9]+$ ]] || (( K < 1 || K > 63 )); then
    echo "[ERRO] K deve estar entre 1 e 63 (QFI 1..63)." >&2
    exit 2
fi

log() {
    printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"
}

ctl() {
    sudo docker exec pfcpsim \
        pfcpctl -s "localhost:${GRPC_PORT}" "$@"
}

base_id_for() {
    local i="$1"
    echo $((10 * (i - 1) + 1))
}

ue_pool_for() {
    local i="$1"
    printf '17.0.%d.0/24\n' "$i"
}

"$SCRIPT_DIR/stop-slices-dynamic.sh" >/dev/null 2>&1 || true
sudo docker rm -f pfcpsim >/dev/null 2>&1 || true

log "Iniciando pfcpsim para K=$K"
sudo docker run -d \
    --name pfcpsim \
    --network host \
    --cap-add NET_ADMIN \
    --cap-add NET_RAW \
    -e PFCPSIM_LOG_LEVEL=info \
    "$IMAGE" \
    -p "$GRPC_PORT" \
    --interface "$UE_CTRL_IFACE" >/dev/null

configured=0
for _ in $(seq 1 30); do
    if ctl service configure \
        --n3-addr "$UPF_N3_IP" \
        --remote-peer-addr "${UPF_CTRL_IP}:${PFCP_PORT}" \
        >/dev/null 2>&1
    then
        configured=1
        break
    fi
    sleep 1
done

if [[ "$configured" -ne 1 ]]; then
    sudo docker logs pfcpsim --tail 120 || true
    echo "[ERRO] pfcpsim não ficou disponível" >&2
    exit 1
fi

log "Estabelecendo associação PFCP"
ctl service associate

printf '0\n' > "$STATE_FILE"

for i in $(seq 1 "$K"); do
    base_id="$(base_id_for "$i")"
    qfi="$i"
    ue_pool="$(ue_pool_for "$i")"

    log "Criando slice$i: baseID/UL-TEID=$base_id QFI=$qfi UE_POOL=$ue_pool"

    ctl session create \
        --count 1 \
        --baseID "$base_id" \
        --ue-pool "$ue_pool" \
        --gnb-addr "$UE_N3_IP" \
        --qfi "$qfi" \
        --session-mbr-uplink "$MBR_KBPS" \
        --session-mbr-downlink "$MBR_KBPS" \
        --app-mbr-uplink "$((MBR_KBPS - 1))" \
        --app-mbr-downlink "$((MBR_KBPS - 1))"

    printf '%s\n' "$i" > "$STATE_FILE"
done

cat <<EOF

PFCP pronto.
K=$K sessões ativas.

Regra dinâmica:
  QFI(i)     = i
  UL TEID(i) = 10*(i-1)+1
  DL TEID(i) = UL TEID+1
  UE pool(i) = 17.0.i.0/24
  UE IP(i)   = 17.0.i.1
  MBR        = ${MBR_KBPS} kbps

EOF
