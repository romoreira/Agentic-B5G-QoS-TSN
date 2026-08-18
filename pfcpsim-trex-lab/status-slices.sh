#!/usr/bin/env bash
set -Eeuo pipefail

LAB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$LAB_DIR/slices.env"

echo "=== pfcpsim ==="
sudo docker ps -a --filter name='^/pfcpsim$'

echo
echo "=== PFCP ==="
ping -c 1 -W 2 -I "$UE_CTRL_IFACE" "$UPF_CTRL_IP" || true

echo
echo "=== N3 ==="
ip -brief addr show "$UE_N3_IFACE" 2>/dev/null || \
    echo "$UE_N3_IFACE não está no kernel; possivelmente foi entregue ao DPDK/TRex."

echo
echo "=== RETURN ==="
ip -brief addr show "$UE_RET_IFACE"
ip neigh show "$UPF_RET_IP" dev "$UE_RET_IFACE" || true

echo
echo "=== Perfis ==="
printf '%-8s %-12s %-8s %-6s %-16s\n' \
    "SLICE" "UE-IP" "UL-TEID" "QFI" "MBR"
printf '%-8s %-12s %-8s %-6s %-16s\n' \
    "slice1" "$SLICE1_UE_IP" "$SLICE1_UL_TEID" "$SLICE1_QFI" "$SLICE1_MBR_KBPS"
printf '%-8s %-12s %-8s %-6s %-16s\n' \
    "slice2" "$SLICE2_UE_IP" "$SLICE2_UL_TEID" "$SLICE2_QFI" "$SLICE2_MBR_KBPS"
printf '%-8s %-12s %-8s %-6s %-16s\n' \
    "slice3" "$SLICE3_UE_IP" "$SLICE3_UL_TEID" "$SLICE3_QFI" "$SLICE3_MBR_KBPS"

echo
echo "=== Logs PFCP recentes ==="
sudo docker logs pfcpsim --tail 80 2>&1 || true
