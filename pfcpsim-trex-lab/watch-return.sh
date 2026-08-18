#!/usr/bin/env bash
set -Eeuo pipefail

LAB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

SLICE="${1:-slice1}"
SLICE="${SLICE,,}"

case "$SLICE" in
    slice1|slice2|slice3) ;;
    *)
        echo "Uso: $0 {slice1|slice2|slice3}" >&2
        exit 2
        ;;
esac

PREFIX="${SLICE^^}"
UE_IP="$(eval "printf '%s' \"\${${PREFIX}_UE_IP}\"")"

echo "Escutando pacote já DECAPSULADO em $UE_RET_IFACE"
echo "Esperado: src=$UE_IP dst=$UE_RET_IP"
echo

exec sudo tcpdump \
    -i "$UE_RET_IFACE" \
    -nn \
    -e \
    -vv \
    "src host $UE_IP and dst host $UE_RET_IP"
