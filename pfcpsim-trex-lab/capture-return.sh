#!/usr/bin/env bash
set -Eeuo pipefail

LAB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

SLICE="${1:-slice1}"
DURATION="${2:-10}"
OUT="${3:-$LAB_DIR/${SLICE}-return-$(date '+%Y%m%d-%H%M%S').pcap}"

SLICE="${SLICE,,}"

case "$SLICE" in
    slice1|slice2|slice3) ;;
    *)
        echo "Uso: $0 {slice1|slice2|slice3} [segundos] [arquivo.pcap]" >&2
        exit 2
        ;;
esac

[[ "$DURATION" =~ ^[1-9][0-9]*$ ]] || {
    echo "Duração inválida: $DURATION" >&2
    exit 2
}

PREFIX="${SLICE^^}"
UE_IP="$(eval "printf '%s' \"\${${PREFIX}_UE_IP}\"")"

echo "Capturando RETURN por ${DURATION}s..."
echo "Interface : $UE_RET_IFACE"
echo "Filtro    : src $UE_IP -> dst $UE_RET_IP"
echo "PCAP      : $OUT"

sudo timeout -s INT "$DURATION" \
    tcpdump \
    -i "$UE_RET_IFACE" \
    -nn \
    -s 0 \
    -U \
    -w "$OUT" \
    "src host $UE_IP and dst host $UE_RET_IP" \
    >/dev/null 2>&1 || true

COUNT="$(
    sudo tcpdump -nn -r "$OUT" \
        "src host $UE_IP and dst host $UE_RET_IP" \
        2>/dev/null |
    wc -l
)"

echo
echo "Pacotes recebidos após o UPF: $COUNT"
echo "PCAP: $OUT"

if [[ "$COUNT" -gt 0 ]]; then
    echo "[OK] Caminho N3 -> UPF -> RETURN comprovado."
else
    echo "[ATENÇÃO] Nenhum pacote correspondente foi recebido."
fi
