#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

LAB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

TARGET="${1:-slice1}"
TARGET="${TARGET,,}"

case "$TARGET" in
    slice1|slice2|slice3|all) ;;
    *)
        echo "Uso: $0 {slice1|slice2|slice3|all}" >&2
        exit 2
        ;;
esac

log() {
    printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"
}

ctl() {
    sudo docker exec pfcpsim \
        pfcpctl -s "localhost:${GRPC_PORT}" "$@"
}

create_slice() {
    local name="$1"
    local prefix="${name^^}"

    local base_id qfi ue_pool mbr

    base_id="$(eval "printf '%s' \"\${${prefix}_BASE_ID}\"")"
    qfi="$(eval "printf '%s' \"\${${prefix}_QFI}\"")"
    ue_pool="$(eval "printf '%s' \"\${${prefix}_UE_POOL}\"")"
    mbr="$(eval "printf '%s' \"\${${prefix}_MBR_KBPS}\"")"

    log "Criando $name: baseID/UL-TEID=$base_id QFI=$qfi UE_POOL=$ue_pool"

    ctl session create \
        --count 1 \
        --baseID "$base_id" \
        --ue-pool "$ue_pool" \
        --gnb-addr "$UE_N3_IP" \
        --qfi "$qfi" \
        --session-mbr-uplink "$mbr" \
        --session-mbr-downlink "$mbr" \
        --app-mbr-uplink "$((mbr - 1))" \
        --app-mbr-downlink "$((mbr - 1))"
}

# Cada execução começa limpa para tornar o teste reproduzível.
sudo docker rm -f pfcpsim >/dev/null 2>&1 || true

log "Iniciando pfcpsim"
sudo docker run -d \
    --name pfcpsim \
    --network host \
    --cap-add NET_ADMIN \
    --cap-add NET_RAW \
    -e PFCPSIM_LOG_LEVEL=info \
    "$IMAGE" \
    -p "$GRPC_PORT" \
    --interface "$UE_CTRL_IFACE" >/dev/null

log "Aguardando gRPC e configurando PFCP"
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

case "$TARGET" in
    slice1)
        create_slice slice1
        ;;
    slice2)
        create_slice slice2
        ;;
    slice3)
        create_slice slice3
        ;;
    all)
        create_slice slice1
        create_slice slice2
        create_slice slice3
        ;;
esac

cat <<SUMMARY

PFCP pronto.

Criado: $TARGET

Caminho de uplink:
  TRex
    |
    | GTP-U / UDP 2152
    | outer: $UE_N3_IP -> $UPF_N3_IP
    v
  OMEC BESS-UPF
    |
    | GTP-U decap + FAR forward
    v
  UPF RETURN $UPF_RET_IP
    |
    v
  UE RETURN $UE_RET_IP ($UE_RET_IFACE)

Para o primeiro teste:
  UL TEID = $SLICE1_UL_TEID
  UE IP   = $SLICE1_UE_IP
  DESTINO = $UE_RET_IP

SUMMARY
