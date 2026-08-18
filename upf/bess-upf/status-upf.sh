#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/config/upf.env"

bessctl() {
  sudo docker exec bess /opt/bess/bessctl/bessctl "$@"
}

echo '--- Containers ---'
sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'

echo
echo '--- BESS ports ---'
bessctl show port || true

echo
echo '--- Pipeline essencial ---'
bessctl show module pdrLookup || true
bessctl show module executeFAR || true
bessctl show module gtpuEncap || true

echo
echo '--- Rotas BESS N3 ---'
bessctl show module "${N3_IFACE}Routes" || true

echo
echo '--- Rotas BESS N6 ---'
bessctl show module "${N6_IFACE}Routes" || true

echo
echo '--- Rotas e vizinhos Linux ---'
ip route get "$UE_N3_IP" || true
ip route get "$MEC_N6_IP" || true
ip neigh show "$UE_N3_IP" dev "$N3_IFACE" || true
ip neigh show "$MEC_N6_IP" dev "$N6_IFACE" || true

echo
echo '--- Interfaces e aliases PCI ---'
ip -d link show "$N3_IFACE" 2>/dev/null |
  grep -E '^[0-9]+:|alias ' || true
ip -d link show "$N6_IFACE" 2>/dev/null |
  grep -E '^[0-9]+:|alias ' || true

echo
echo '--- PFCP sessions ---'
curl -fsS http://127.0.0.1:8080/metrics |
  grep pfcp_sessions || true

echo
echo '--- Listeners ---'
sudo ss -ltnp | grep 10514 || true
sudo ss -lunp | grep 8805 || true
