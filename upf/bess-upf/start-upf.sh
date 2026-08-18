#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/config/upf.env"

log()  { printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"; }
warn() { printf '\n[AVISO] %s\n' "$*" >&2; }
die()  { printf '\n[ERRO] %s\n' "$*" >&2; exit 1; }

norm_mac() {
  printf '%s\n' "$1" | tr '[:upper:]' '[:lower:]'
}

mac_module_suffix() {
  printf '%s\n' "$1" | tr -d ':' | tr '[:lower:]' '[:upper:]'
}

bessctl() {
  sudo docker exec bess /opt/bess/bessctl/bessctl "$@"
}

wait_bess() {
    for _ in $(seq 1 45); do
        if sudo docker exec bess bash -lc \
          'timeout 1 bash -c "</dev/tcp/127.0.0.1/10514"' \
          >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done

    sudo docker logs bess --tail 120 || true
    die "daemon BESS não abriu a porta gRPC 10514"
}

wait_bess_route() {
  local iface="$1"
  local peer_mac="$2"
  local route_module="${iface}Routes"
  local update_module="${iface}DstMAC$(mac_module_suffix "$peer_mac")"
  local output=""

  for _ in $(seq 1 30); do
    output="$(bessctl show module "$route_module" 2>/dev/null || true)"
    if grep -q -- "$update_module" <<<"$output"; then
      log "Rota BESS instalada: $route_module -> $update_module"
      return 0
    fi
    sleep 1
  done

  printf '%s\n' "$output" >&2
  sudo docker logs bess-routectl --tail 120 || true
  die "rota para o MAC $peer_mac não foi instalada em $route_module"
}

N3_IP="${N3_CIDR%%/*}"
N6_IP="${N6_CIDR%%/*}"
CTRL_IP="${CTRL_CIDR%%/*}"

N3_MAC_EXPECTED="$(norm_mac "$UPF_N3_MAC")"
N6_MAC_EXPECTED="$(norm_mac "$UPF_N6_MAC")"
UE_N3_MAC="$(norm_mac "$UE_N3_MAC")"
MEC_N6_MAC="$(norm_mac "$MEC_N6_MAC")"

log "Preparando interfaces, aliases PCI e endereços"
sudo ip link set dev "$N3_IFACE" alias "$N3_PCI"
sudo ip link set dev "$N6_IFACE" alias "$N6_PCI"

for pair in \
  "$N3_IFACE|$N3_CIDR" \
  "$N6_IFACE|$N6_CIDR" \
  "$CTRL_IFACE|$CTRL_CIDR"; do
  iface="${pair%%|*}"
  cidr="${pair#*|}"
  sudo ip link set dev "$iface" up
  sudo ip link set dev "$iface" mtu "$MTU"
  sudo ip -4 addr replace "$cidr" dev "$iface"
done

sudo sysctl -w net.ipv4.ip_forward=1 >/dev/null

log "Configurando vizinhos e rotas host /32 exigidas pelo bess-routectl"
# O route_control.py do OMEC ignora rotas diretamente conectadas sem gateway.
# O próprio peer é usado como next-hop explícito com onlink.
sudo ip neigh replace "$UE_N3_IP" \
  lladdr "$UE_N3_MAC" \
  dev "$N3_IFACE" \
  nud permanent

sudo ip route replace "$UE_N3_IP/32" \
  via "$UE_N3_IP" \
  dev "$N3_IFACE" \
  onlink \
  src "$N3_IP"

sudo ip neigh replace "$MEC_N6_IP" \
  lladdr "$MEC_N6_MAC" \
  dev "$N6_IFACE" \
  nud permanent

sudo ip route replace "$MEC_N6_IP/32" \
  via "$MEC_N6_IP" \
  dev "$N6_IFACE" \
  onlink \
  src "$N6_IP"

ip route get "$UE_N3_IP"
ip route get "$MEC_N6_IP"
ip neigh show "$UE_N3_IP" dev "$N3_IFACE"
ip neigh show "$MEC_N6_IP" dev "$N6_IFACE"

log "Configurando hugepages"
sudo mkdir -p /dev/hugepages
mountpoint -q /dev/hugepages ||
  sudo mount -t hugetlbfs nodev /dev/hugepages
sudo sysctl -w "vm.nr_hugepages=$HUGEPAGES" >/dev/null

log "Removendo runtime anterior"
sudo docker rm -f pfcpiface bess-routectl bess 2>/dev/null || true

log "Iniciando BESS"
sudo docker compose \
  -f "$CONFIG_DIR/docker-compose-dpdk.yml" \
  up -d bess

wait_bess

log "Criando a pipeline UP4"
sudo docker exec bess bash -lc \
  'cd /opt/bess/bessctl && ./bessctl run up4'

bessctl show module pdrLookup >/dev/null 2>&1 ||
  die "pipeline UP4 não contém pdrLookup"
bessctl show module executeFAR >/dev/null 2>&1 ||
  die "pipeline UP4 não contém executeFAR"

log "Validando portas DPDK"
ports_output="$(bessctl show port)"
printf '%s\n' "$ports_output"

n3_seen="$(printf '%s\n' "$ports_output" |
  awk -v p="${N3_IFACE}Fast" '
    $1 == p {
      for (i=1; i<=NF; i++) {
        if ($i=="HWaddr") {
          print $(i+1)
          exit
        }
      }
    }')"

n6_seen="$(printf '%s\n' "$ports_output" |
  awk -v p="${N6_IFACE}Fast" '
    $1 == p {
      for (i=1; i<=NF; i++) {
        if ($i=="HWaddr") {
          print $(i+1)
          exit
        }
      }
    }')"

[[ "$(norm_mac "$n3_seen")" == "$N3_MAC_EXPECTED" ]] || {
  die "N3 incorreta: esperado $N3_MAC_EXPECTED, detectado ${n3_seen:-vazio}"
}

[[ "$(norm_mac "$n6_seen")" == "$N6_MAC_EXPECTED" ]] || {
  die "N6 incorreta: esperado $N6_MAC_EXPECTED, detectado ${n6_seen:-vazio}"
}

log "Iniciando bess-routectl"
sudo docker run -d \
  --name bess-routectl \
  --restart unless-stopped \
  --network host \
  --pid container:bess \
  --entrypoint python3 \
  -v "$UPF_DIR/conf/route_control.py:/route_control.py:ro" \
  "$MLX5_BESS_IMAGE" \
  /route_control.py -i "$N3_IFACE" "$N6_IFACE"

wait_bess_route "$N3_IFACE" "$UE_N3_MAC"
wait_bess_route "$N6_IFACE" "$MEC_N6_MAC"

log "Iniciando pfcpiface"
sudo docker compose \
  -f "$CONFIG_DIR/docker-compose-dpdk.yml" \
  up -d pfcpiface

pfcp_ready=0
for _ in $(seq 1 20); do
  running="$(sudo docker inspect -f '{{.State.Running}}' pfcpiface 2>/dev/null || true)"
  status="$(sudo docker inspect -f '{{.State.Status}}' pfcpiface 2>/dev/null || true)"

  if [[ "$running" == true && "$status" == running ]]; then
    sleep 2
    running="$(sudo docker inspect -f '{{.State.Running}}' pfcpiface 2>/dev/null || true)"
    if [[ "$running" == true ]]; then
      pfcp_ready=1
      break
    fi
  fi
  sleep 1
done

if [[ "$pfcp_ready" -ne 1 ]]; then
  sudo docker logs pfcpiface --tail 120 || true
  die "pfcpiface não permaneceu ativo"
fi

log "Runtime UPF pronto"
sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'

echo
echo "Pipeline UP4:"
bessctl show module pdrLookup | head -3
bessctl show module executeFAR | head -3

echo
echo "Rota N3 no BESS:"
bessctl show module "${N3_IFACE}Routes"

echo
echo "Rota N6 no BESS:"
bessctl show module "${N6_IFACE}Routes"

cat <<MSG

ATENÇÃO:
  O BESS foi recriado e a pipeline UP4 foi carregada novamente.
  Recrie as sessões PFCP no node-ue somente depois desta mensagem.
  Sessões criadas antes de um reload da pipeline não permanecem instaladas.

Endereços esperados:
  N3 UPF:  $N3_IP
  N3 UE:   $UE_N3_IP ($UE_N3_MAC)
  N6 UPF:  $N6_IP
  N6 MEC:  $MEC_N6_IP ($MEC_N6_MAC)
  PFCP:    $CTRL_IP:8805
MSG
