#!/usr/bin/env bash
# setup-upf.sh — FABRIC UPF / OMEC BESS-UPF / DPDK mlx5
# Topologia atual da slice:
#   UPF N3=enp7s0np0 10.10.10.1/24
#   UPF N6=enp8s0np0 10.20.20.1/24
#   UPF PFCP=enp9s0 10.30.30.1/24
#   UE N3=10.10.10.2/24
#   MEC N6=10.20.20.2/24
# Usa imagens prontas com métricas por slice publicadas no Docker Hub.
# Interfaces e MACs são lidos do fabric-topology.env gerado pelo notebook.
# Os nomes Linux são validados pelo MAC, evitando dados de slices anteriores.
# Validado para Ubuntu 22.04 e ConnectX-6.
#
# Uso:
#   chmod +x setup-upf-rtx6000-slice-metrics.sh
#   ./setup-upf-rtx6000-slice-metrics.sh
#
# Opções:
#   INSTALL_MLNX_OFED=1 ./setup-upf-rtx6000-slice-metrics.sh
#   START_UPF=0 ./setup-upf-rtx6000-slice-metrics.sh
#   N3_IFACE=... N6_IFACE=... CTRL_IFACE=... ./setup-upf-rtx6000-slice-metrics.sh
#   UE_N3_MAC=... MEC_N6_MAC=... ./setup-upf-rtx6000-slice-metrics.sh

set -Eeuo pipefail
IFS=$'\n\t'


SCRIPT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

bootstrap_die() {
    echo "[ERRO] $*" >&2
    exit 1
}

find_topology_config() {
    local candidate

    if [[ -n "${FABRIC_TOPOLOGY_CONFIG:-}" ]]; then
        [[ -f "$FABRIC_TOPOLOGY_CONFIG" ]] ||
            bootstrap_die "FABRIC_TOPOLOGY_CONFIG não existe: $FABRIC_TOPOLOGY_CONFIG"
        printf '%s\n' "$FABRIC_TOPOLOGY_CONFIG"
        return
    fi

    for candidate in \
        "$SCRIPT_ROOT/fabric-topology.env" \
        "$SCRIPT_ROOT/config/fabric-topology.env" \
        "$HOME/NetAIAPP-Adaptive-Cloud-Game/fabric-topology.env" \
        "$HOME/fabric-topology.env"
    do
        if [[ -f "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return
        fi
    done

    bootstrap_die "fabric-topology.env não encontrado. Gere-o no notebook FABRIC."
}

TOPOLOGY_CONFIG="$(find_topology_config)"
# shellcheck disable=SC1090
source "$TOPOLOGY_CONFIG"

# ============================================================
# Topologia Loopback sem MEC
#
# RET assume o papel lógico de core/N6 dentro do OMEC/BESS.
#
# FABRIC:
#   UPF_RET_* <-> UE_RET_*
#
# Compatibilidade interna:
#   UPF_RET_* -> UPF_N6_*
#   UE_RET_*  -> MEC_N6_*
# ============================================================

UPF_N6_CIDR="${UPF_N6_CIDR:-${UPF_RET_CIDR:-}}"
UPF_N6_IFACE="${UPF_N6_IFACE:-${UPF_RET_IFACE:-}}"
UPF_N6_MAC="${UPF_N6_MAC:-${UPF_RET_MAC:-}}"

MEC_N6_IP="${MEC_N6_IP:-${UE_RET_IP:-}}"
MEC_N6_MAC="${MEC_N6_MAC:-${UE_RET_MAC:-}}"

required_config_vars=(
    UPF_N3_CIDR UPF_N3_IFACE UPF_N3_MAC
    UPF_N6_CIDR UPF_N6_IFACE UPF_N6_MAC
    UPF_CTRL_CIDR UPF_CTRL_IFACE UPF_CTRL_MAC
    UE_N3_IP UE_N3_MAC UE_CTRL_IP
    MEC_N6_IP MEC_N6_MAC
)

for var_name in "${required_config_vars[@]}"; do
    [[ -n "${!var_name:-}" ]] ||
        bootstrap_die "Variável obrigatória ausente em $TOPOLOGY_CONFIG: $var_name"
done

# Configuração real vinda do notebook.
N3_CIDR="${N3_CIDR:-$UPF_N3_CIDR}"
N6_CIDR="${N6_CIDR:-$UPF_N6_CIDR}"
CTRL_CIDR="${CTRL_CIDR:-$UPF_CTRL_CIDR}"

UE_N3_IP="${UE_N3_IP_OVERRIDE:-$UE_N3_IP}"
MEC_N6_IP="${MEC_N6_IP_OVERRIDE:-$MEC_N6_IP}"
UE_CTRL_IP="${UE_CTRL_IP_OVERRIDE:-$UE_CTRL_IP}"

N3_IFACE="${N3_IFACE:-$UPF_N3_IFACE}"
N6_IFACE="${N6_IFACE:-$UPF_N6_IFACE}"
CTRL_IFACE="${CTRL_IFACE:-$UPF_CTRL_IFACE}"

N3_IFACE_FALLBACK=""
N6_IFACE_FALLBACK=""
CTRL_IFACE_FALLBACK=""

UPF_N3_MAC="${UPF_N3_MAC_OVERRIDE:-$UPF_N3_MAC}"
UPF_N6_MAC="${UPF_N6_MAC_OVERRIDE:-$UPF_N6_MAC}"
UPF_CTRL_MAC="${UPF_CTRL_MAC_OVERRIDE:-$UPF_CTRL_MAC}"
UE_N3_MAC="${UE_N3_MAC_OVERRIDE:-$UE_N3_MAC}"
MEC_N6_MAC="${MEC_N6_MAC_OVERRIDE:-$MEC_N6_MAC}"

WORKDIR="${WORKDIR:-$SCRIPT_ROOT/bess-upf}"
UPF_DIR="${UPF_DIR:-$WORKDIR/upf}"
CONFIG_DIR="${CONFIG_DIR:-$WORKDIR/config}"
LOG_DIR="${LOG_DIR:-$WORKDIR/logs}"

# O clone do UPF é mantido apenas para fornecer conf/route_control.py.
UPF_REPO="${UPF_REPO:-https://github.com/omec-project/upf.git}"
UPF_REF="${UPF_REF:-561ce402454e715ceebf426c5e91074d0859606a}"

# Imagens prontas publicadas no Docker Hub
MLX5_BESS_IMAGE="${MLX5_BESS_IMAGE:-moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5}"
# Slice policer (sliceMeter). Defaults keep the 1 Gb/s policing used so far;
# the capacity campaign overrides them to measure the UPF without the policer.
SLICE_N6_BPS="${SLICE_N6_BPS:-1000000000}"
SLICE_N3_BPS="${SLICE_N3_BPS:-1000000000}"
SLICE_N6_BURST_BYTES="${SLICE_N6_BURST_BYTES:-12500000}"
SLICE_N3_BURST_BYTES="${SLICE_N3_BURST_BYTES:-12500000}"
PFCP_IMAGE="${PFCP_IMAGE:-moreirar/upf-pfcp:2.4.4-tas-slice-metrics}"

HUGEPAGES="${HUGEPAGES:-1024}"
MTU="${MTU:-1500}"
START_UPF="${START_UPF:-1}"
INSTALL_MLNX_OFED="${INSTALL_MLNX_OFED:-auto}"

OFED_VERSION="${OFED_VERSION:-5.9-0.5.6.0}"
OFED_ARCHIVE="MLNX_OFED_LINUX-${OFED_VERSION}-ubuntu22.04-x86_64.tgz"
OFED_URL="${OFED_URL:-https://www.mellanox.com/downloads/ofed/MLNX_OFED-${OFED_VERSION}/${OFED_ARCHIVE}}"

mkdir -p "$WORKDIR" "$CONFIG_DIR" "$LOG_DIR"
cp -f "$TOPOLOGY_CONFIG" "$CONFIG_DIR/fabric-topology.env"
LOG_FILE="$LOG_DIR/setup-upf-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$LOG_FILE") 2>&1

log()  { printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"; }
warn() { printf '\n[AVISO] %s\n' "$*" >&2; }
die()  { printf '\n[ERRO] %s\n' "$*" >&2; exit 1; }
trap 'rc=$?; echo "[ERRO] linha ${BASH_LINENO[0]}, código $rc. Log: $LOG_FILE" >&2; exit $rc' ERR

cidr_ip() { printf '%s\n' "${1%%/*}"; }
norm_mac() { printf '%s\n' "$1" | tr '[:upper:]' '[:lower:]'; }

valid_mac() {
    [[ "${1:-}" =~ ^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$ ]] &&
    [[ "$(norm_mac "$1")" != "00:00:00:00:00:00" ]]
}

mac_by_iface() {
    local iface="$1" mac
    mac="$(cat "/sys/class/net/$iface/address" 2>/dev/null || true)"
    valid_mac "$mac" || die "MAC local inválido para $iface: ${mac:-vazio}"
    norm_mac "$mac"
}

peer_mac_from_neigh() {
    local iface="$1" peer_ip="$2"
    ip neigh show "$peer_ip" dev "$iface" 2>/dev/null |
      awk '/lladdr/ {for (i=1; i<=NF; i++) if ($i=="lladdr") {print $(i+1); exit}}'
}

resolve_peer_mac() {
    local role="$1" iface="$2" peer_ip="$3" explicit="${4:-}" found=""

    if [[ -n "$explicit" ]]; then
        valid_mac "$explicit" || die "$role: MAC informado é inválido: $explicit"
        norm_mac "$explicit"
        return 0
    fi

    sudo ip neigh del "$peer_ip" dev "$iface" 2>/dev/null || true

    if command -v arping >/dev/null 2>&1; then
        sudo arping -c 3 -w 5 -I "$iface" "$peer_ip" >/dev/null 2>&1 || true
    fi

    found="$(peer_mac_from_neigh "$iface" "$peer_ip" || true)"

    if ! valid_mac "$found"; then
        ping -c 2 -W 2 -I "$iface" "$peer_ip" >/dev/null 2>&1 || true
        found="$(peer_mac_from_neigh "$iface" "$peer_ip" || true)"
    fi

    valid_mac "$found" ||
        die "$role: não foi possível descobrir o MAC de $peer_ip em $iface. Confirme que o peer está ativo ou execute com ${role}_MAC=aa:bb:cc:dd:ee:ff"

    norm_mac "$found"
}

pci_by_iface() {
    local iface="$1" pci
    pci="$(ethtool -i "$iface" 2>/dev/null |
        awk -F': ' '/^bus-info:/ {print $2; exit}')"
    [[ "$pci" =~ ^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$ ]] ||
        die "PCI inválido ou ausente para $iface: ${pci:-vazio}"
    printf '%s\n' "$pci"
}

iface_by_ip() {
    local wanted="$1"
    ip -o -4 addr show | awk -v x="$wanted" '{split($4,a,"/"); if(a[1]==x){print $2; exit}}'
}

iface_by_mac() {
    local wanted path current
    wanted="$(norm_mac "$1")"

    for path in /sys/class/net/*/address; do
        [[ -r "$path" ]] || continue
        current="$(norm_mac "$(cat "$path")")"
        if [[ "$current" == "$wanted" ]]; then
            basename "$(dirname "$path")"
            return 0
        fi
    done

    return 1
}

resolve_iface() {
    local role="$1" configured="$2" expected_mac="$3"
    local found="" actual=""

    if [[ -e "/sys/class/net/$configured" ]]; then
        actual="$(mac_by_iface "$configured")"
        if [[ "$(norm_mac "$actual")" == "$(norm_mac "$expected_mac")" ]]; then
            echo "$configured"
            return 0
        fi
    fi

    found="$(iface_by_mac "$expected_mac" || true)"
    [[ -n "$found" ]] ||
        die "$role: interface com MAC $expected_mac não encontrada"

    warn "$role: '$configured' mudou; usando '$found' pela MAC"
    echo "$found"
}

apt_optional() {
    apt-cache show "$1" >/dev/null 2>&1 &&
        sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "$1" ||
        warn "Pacote opcional indisponível: $1"
}

clone_repo() {
    local url="$1" dir="$2" ref="$3"
    if [[ ! -d "$dir/.git" ]]; then
        git clone --recurse-submodules "$url" "$dir"
    else
        git -C "$dir" fetch --all --tags --prune
        git -C "$dir" submodule update --init --recursive
    fi
    if [[ -n "$ref" ]]; then
        git -C "$dir" checkout "$ref"
        git -C "$dir" submodule update --init --recursive
    fi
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

# 1. Sistema
log "Topologia carregada de $TOPOLOGY_CONFIG"
printf 'Slice: %s\n' "${FABRIC_SLICE_NAME:-desconhecido}"
log "Validando Ubuntu"
source /etc/os-release
[[ "${ID:-}" == ubuntu ]] || die "Distribuição não suportada: ${ID:-}"
[[ "${VERSION_ID:-}" == 22.04 ]] ||
    warn "O fluxo foi validado em Ubuntu 22.04; detectado ${VERSION_ID:-}"

log "Instalando dependências"
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  build-essential git make curl wget jq ca-certificates \
  net-tools iproute2 iputils-ping iputils-arping tcpdump ethtool pciutils \
  python3 python3-pip docker.io \
  libibverbs1 ibverbs-providers librdmacm1 libmlx5-1 \
  rdma-core infiniband-diags \
  automake flex pkg-config swig libgfortran5 bison chrpath tk \
  libnl-3-dev dpatch graphviz libltdl-dev autotools-dev gfortran \
  libfuse2 debhelper m4 libnl-route-3-dev autoconf

apt_optional docker-compose-v2
apt_optional docker-buildx
apt_optional docker-buildx-plugin
apt_optional "linux-modules-extra-$(uname -r)"

sudo systemctl enable --now docker
sudo docker version >/dev/null
sudo docker compose version

log "Parando runtime UPF anterior antes da redescoberta de rede"
sudo docker rm -f pfcpiface bess-routectl bess 2>/dev/null || true

# 2. Interfaces e drivers
log "Carregando mlx5/RDMA"
sudo modprobe mlx5_core
sudo modprobe ib_uverbs || true
sudo modprobe rdma_ucm || true
sudo modprobe mlx5_ib || true
sudo udevadm settle || true

N3_IFACE="$(resolve_iface N3 "$N3_IFACE" "$UPF_N3_MAC")"
N6_IFACE="$(resolve_iface N6 "$N6_IFACE" "$UPF_N6_MAC")"
CTRL_IFACE="$(resolve_iface CTRL "$CTRL_IFACE" "$UPF_CTRL_MAC")"

[[ "$N3_IFACE" != "$N6_IFACE" && "$N3_IFACE" != "$CTRL_IFACE" &&
   "$N6_IFACE" != "$CTRL_IFACE" ]] || die "N3, N6 e CTRL devem ser interfaces distintas"

N3_PCI="$(pci_by_iface "$N3_IFACE")"
N6_PCI="$(pci_by_iface "$N6_IFACE")"
CTRL_IP="$(cidr_ip "$CTRL_CIDR")"

log "Mapeamento detectado"
printf 'N3:   %s %s MAC=%s PCI=%s\n'   "$N3_IFACE" "$N3_CIDR" "$(cat /sys/class/net/$N3_IFACE/address)" "$N3_PCI"
printf 'N6:   %s %s MAC=%s PCI=%s\n'   "$N6_IFACE" "$N6_CIDR" "$(cat /sys/class/net/$N6_IFACE/address)" "$N6_PCI"
printf 'CTRL: %s %s MAC=%s\n'   "$CTRL_IFACE" "$CTRL_CIDR" "$(cat /sys/class/net/$CTRL_IFACE/address)"

log "Aplicando aliases PCI usados pelo OMEC BESS"
sudo ip link set dev "$N3_IFACE" alias "$N3_PCI"
sudo ip link set dev "$N6_IFACE" alias "$N6_PCI"

[[ "$(cat "/sys/class/net/$N3_IFACE/ifalias")" == "$N3_PCI" ]] ||
  die "Falha ao aplicar alias PCI em $N3_IFACE"
[[ "$(cat "/sys/class/net/$N6_IFACE/ifalias")" == "$N6_PCI" ]] ||
  die "Falha ao aplicar alias PCI em $N6_IFACE"

log "Aplicando IPs e MTU"
for pair in "$N3_IFACE|$N3_CIDR" "$N6_IFACE|$N6_CIDR" "$CTRL_IFACE|$CTRL_CIDR"; do
    iface="${pair%%|*}"; cidr="${pair#*|}"
    sudo ip link set dev "$iface" up
    sudo ip -4 addr flush dev "$iface"
    sudo ip addr add "$cidr" dev "$iface"
    sudo ip link set dev "$iface" mtu "$MTU"
done

sudo sysctl -w net.ipv4.ip_forward=1
echo 'net.ipv4.ip_forward=1' | sudo tee /etc/sysctl.d/91-bess-upf-forwarding.conf >/dev/null
ip -br addr show "$N3_IFACE"
ip -br addr show "$N6_IFACE"
ip -br addr show "$CTRL_IFACE"

# Valida MACs locais contra o arquivo gerado pelo FABRIC.
ACTUAL_UPF_N3_MAC="$(mac_by_iface "$N3_IFACE")"
ACTUAL_UPF_N6_MAC="$(mac_by_iface "$N6_IFACE")"
ACTUAL_UPF_CTRL_MAC="$(mac_by_iface "$CTRL_IFACE")"

[[ "$(norm_mac "$ACTUAL_UPF_N3_MAC")" == "$(norm_mac "$UPF_N3_MAC")" ]] ||
  die "MAC N3 diverge: atual=$ACTUAL_UPF_N3_MAC config=$UPF_N3_MAC"
[[ "$(norm_mac "$ACTUAL_UPF_N6_MAC")" == "$(norm_mac "$UPF_N6_MAC")" ]] ||
  die "MAC N6 diverge: atual=$ACTUAL_UPF_N6_MAC config=$UPF_N6_MAC"
[[ "$(norm_mac "$ACTUAL_UPF_CTRL_MAC")" == "$(norm_mac "$UPF_CTRL_MAC")" ]] ||
  die "MAC CTRL diverge: atual=$ACTUAL_UPF_CTRL_MAC config=$UPF_CTRL_MAC"

UPF_N3_MAC="$(norm_mac "$ACTUAL_UPF_N3_MAC")"
UPF_N6_MAC="$(norm_mac "$ACTUAL_UPF_N6_MAC")"
UPF_CTRL_MAC="$(norm_mac "$ACTUAL_UPF_CTRL_MAC")"

# Como os peers já vêm preenchidos, resolve_peer_mac não usa ARP.
UE_N3_MAC="$(resolve_peer_mac UE_N3 "$N3_IFACE" "$UE_N3_IP" "$UE_N3_MAC")"
MEC_N6_MAC="$(resolve_peer_mac MEC_N6 "$N6_IFACE" "$MEC_N6_IP" "$MEC_N6_MAC")"

log "MACs resolvidos"
printf 'UPF N3:  %s\n' "$UPF_N3_MAC"
printf 'UE N3:   %s\n' "$UE_N3_MAC"
printf 'UPF N6:  %s\n' "$UPF_N6_MAC"
printf 'MEC N6:  %s\n' "$MEC_N6_MAC"
printf 'UPF CTRL:%s\n' "$UPF_CTRL_MAC"

lspci -nn | grep -Ei 'Mellanox|NVIDIA.*Ethernet' || die "Mellanox não encontrada"
ethtool -i "$N3_IFACE"
ethtool -i "$N6_IFACE"

# 3. OFED userspace opcional
rdma_ok=0
[[ -d /dev/infiniband ]] && ibv_devinfo >/dev/null 2>&1 && rdma_ok=1

install_ofed=0
case "$INSTALL_MLNX_OFED" in
  1|yes|true) install_ofed=1 ;;
  0|no|false) install_ofed=0 ;;
  auto) [[ "$rdma_ok" -eq 0 ]] && install_ofed=1 ;;
  *) die "INSTALL_MLNX_OFED deve ser auto, 0 ou 1" ;;
esac

if [[ "$install_ofed" -eq 1 ]]; then
    log "Instalando somente MLNX OFED userspace; firmware e driver de kernel não serão trocados"
    tmp="$(mktemp -d)"
    cd "$tmp"
    wget -c "$OFED_URL" -O "$OFED_ARCHIVE"
    tar xzf "$OFED_ARCHIVE"
    cd "MLNX_OFED_LINUX-${OFED_VERSION}-ubuntu22.04-x86_64"
    # --force elimina a confirmação interativa sobre remoção de pacotes
    # conflitantes. As dependências de build já foram instaladas acima.
    sudo DEBIAN_FRONTEND=noninteractive ./mlnxofedinstall \
      --user-space-only \
      --without-fw-update \
      --force
    sudo ldconfig
    cd "$WORKDIR"
    rm -rf "$tmp"
else
    log "RDMA do Ubuntu já funciona; MLNX OFED userspace não será reinstalado"
fi

sudo modprobe ib_uverbs || true
sudo modprobe rdma_ucm || true
sudo modprobe mlx5_ib || true
[[ -d /dev/infiniband ]] || die "/dev/infiniband ausente"
ibv_devinfo >/dev/null || die "ibv_devinfo falhou"

# 4. Hugepages
log "Configurando hugepages"
sudo mkdir -p /dev/hugepages
mountpoint -q /dev/hugepages || sudo mount -t hugetlbfs nodev /dev/hugepages
sudo sysctl -w "vm.nr_hugepages=$HUGEPAGES"
echo "vm.nr_hugepages=$HUGEPAGES" | sudo tee /etc/sysctl.d/90-bess-hugepages.conf >/dev/null
grep -qE '^[^#].*[[:space:]]/dev/hugepages[[:space:]]+hugetlbfs' /etc/fstab ||
  echo 'nodev /dev/hugepages hugetlbfs defaults 0 0' | sudo tee -a /etc/fstab >/dev/null
grep -i Huge /proc/meminfo

# 5. Fonte auxiliar e imagens prontas
log "Obtendo OMEC UPF para route_control.py"
clone_repo "$UPF_REPO" "$UPF_DIR" "$UPF_REF"
git -C "$UPF_DIR" rev-parse HEAD | tee "$LOG_DIR/upf-commit.txt"
[[ -f "$UPF_DIR/conf/route_control.py" ]] ||
  die "route_control.py ausente em $UPF_DIR/conf"

log "Baixando imagens com métricas por slice"
if [[ "${USE_LOCAL_BESS_IMAGE:-0}" == 1 ]]; then
  sudo docker image inspect "$MLX5_BESS_IMAGE" >/dev/null ||
    die "Imagem local ausente: $MLX5_BESS_IMAGE"
else
  sudo docker pull "$MLX5_BESS_IMAGE"
fi
sudo docker pull "$PFCP_IMAGE"

sudo docker image inspect "$MLX5_BESS_IMAGE" >/dev/null ||
  die "Imagem ausente: $MLX5_BESS_IMAGE"
sudo docker image inspect "$PFCP_IMAGE" >/dev/null ||
  die "Imagem ausente: $PFCP_IMAGE"

log "Validando bibliotecas mlx5 na imagem BESS"
sudo docker run --rm \
  --entrypoint /bin/bash \
  "$MLX5_BESS_IMAGE" -lc \
  'find /opt/bess/lib/dpdk-pmds -iname "*mlx5*" -print;
   ldconfig -p | grep -E "mlx5|ibverbs|rdmacm"'

# 6. Configuração OMEC
log "Gerando upf.jsonc"
cat > "$CONFIG_DIR/upf.jsonc" <<EOF
{
  "mode": "dpdk",
  "log_level": "info",
  "max_sessions": 1024,
  "table_sizes": {
    "pdrLookup": 1024,
    "flowMeasure": 1024,
    "appQERLookup": 1024,
    "sessionQERLookup": 1024,
    "farLookup": 1024
  },
  "access": {"ifname": "${N3_IFACE}"},
  "core": {"ifname": "${N6_IFACE}"},
  "measure_upf": true,
  "measure_flow": false,
  "enable_notify_bess": false,
  "enable_end_marker": false,
  "workers": 1,
  "read_timeout": 25,
  "cpiface": {
    "dnn": "internet",
    "hostname": "${CTRL_IP}",
    "http_port": "8080",
    "enable_ue_ip_alloc": false,
    "ue_ip_pool": "10.250.0.0/24"
  },
  "slice_rate_limit_config": {
    "n6_bps": ${SLICE_N6_BPS},
    "n6_burst_bytes": ${SLICE_N6_BURST_BYTES},
    "n3_bps": ${SLICE_N3_BPS},
    "n3_burst_bytes": ${SLICE_N3_BURST_BYTES}
  }
}
EOF

cat > "$CONFIG_DIR/docker-compose-dpdk.yml" <<EOF
services:
  bess:
    image: ${MLX5_BESS_IMAGE}
    container_name: bess
    network_mode: host
    privileged: true
    restart: unless-stopped
    cap_add: [IPC_LOCK, NET_ADMIN, SYS_ADMIN, SYS_NICE, SYS_RESOURCE]
    volumes:
      - ./upf.jsonc:/opt/bess/bessctl/conf/upf.jsonc:ro
      - /sys:/sys
      - /sys/devices/system/node:/sys/devices/system/node
      - /lib/modules:/lib/modules:ro
      - /dev/hugepages:/dev/hugepages
      - /dev/infiniband:/dev/infiniband
    command: -grpc-url=0.0.0.0:10514

  pfcpiface:
    image: ${PFCP_IMAGE}
    container_name: pfcpiface
    network_mode: host
    restart: unless-stopped
    cap_add: [NET_ADMIN]
    depends_on: [bess]
    volumes:
      - ./upf.jsonc:/conf/upf.jsonc:ro
    command: -config /conf/upf.jsonc
EOF

sudo docker compose -f "$CONFIG_DIR/docker-compose-dpdk.yml" config >/dev/null

cat > "$CONFIG_DIR/upf.env" <<EOF
N3_IFACE=${N3_IFACE}
N6_IFACE=${N6_IFACE}
CTRL_IFACE=${CTRL_IFACE}
N3_PCI=${N3_PCI}
N6_PCI=${N6_PCI}
CTRL_IP=${CTRL_IP}
N3_CIDR=${N3_CIDR}
N6_CIDR=${N6_CIDR}
CTRL_CIDR=${CTRL_CIDR}
UE_N3_IP=${UE_N3_IP}
UE_N3_MAC=${UE_N3_MAC}
MEC_N6_IP=${MEC_N6_IP}
MEC_N6_MAC=${MEC_N6_MAC}
UE_CTRL_IP=${UE_CTRL_IP}
UPF_N3_MAC=${UPF_N3_MAC}
UPF_N6_MAC=${UPF_N6_MAC}
UPF_CTRL_MAC=${UPF_CTRL_MAC}
UPF_DIR=${UPF_DIR}
CONFIG_DIR=${CONFIG_DIR}
MLX5_BESS_IMAGE=${MLX5_BESS_IMAGE}
PFCP_IMAGE=${PFCP_IMAGE}
HUGEPAGES=${HUGEPAGES}
MTU=${MTU}
TOPOLOGY_CONFIG=${CONFIG_DIR}/fabric-topology.env
EOF

# 8. Scripts auxiliares
# Runtime no UPF: bess, pfcpiface e bess-routectl.
cat > "$WORKDIR/start-upf.sh" <<'EOF'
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
EOF

cat > "$WORKDIR/stop-upf.sh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
sudo docker rm -f pfcpiface bess-routectl bess 2>/dev/null || true
EOF

cat > "$WORKDIR/status-upf.sh" <<'EOF'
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
EOF

chmod +x "$WORKDIR/start-upf.sh" "$WORKDIR/stop-upf.sh" "$WORKDIR/status-upf.sh"

# 9. Start
if [[ "$START_UPF" == 1 ]]; then
    log "Iniciando UPF"
    "$WORKDIR/start-upf.sh"
    wait_bess
    sudo docker exec bess /opt/bess/bessctl/bessctl show port
    sudo docker exec bess /opt/bess/bessctl/bessctl show pipeline | head -80
    sudo docker logs pfcpiface --tail 50
    sudo docker logs bess-routectl --tail 50
    curl -fsS http://127.0.0.1:8080/metrics | head || true
else
    log "START_UPF=0: instalação concluída sem iniciar containers"
fi

log "Concluído"
cat <<EOF

Arquivos:
  $CONFIG_DIR/upf.jsonc
  $CONFIG_DIR/docker-compose-dpdk.yml
  $CONFIG_DIR/upf.env
  $WORKDIR/start-upf.sh
  $WORKDIR/stop-upf.sh
  $WORKDIR/status-upf.sh

Revisão auxiliar fixada:
  OMEC UPF $UPF_REF

Imagens:
  BESS $MLX5_BESS_IMAGE
  PFCP $PFCP_IMAGE

Mapeamento:
  N3      $N3_IFACE  $N3_CIDR  MAC=$UPF_N3_MAC  PCI=$N3_PCI
  UE N3   $UE_N3_IP  MAC=$UE_N3_MAC
  N6      $N6_IFACE  $N6_CIDR  MAC=$UPF_N6_MAC  PCI=$N6_PCI
  MEC N6  $MEC_N6_IP  MAC=$MEC_N6_MAC
  CONTROL $CTRL_IFACE  $CTRL_CIDR  MAC=$UPF_CTRL_MAC
  PFCP NodeID $CTRL_IP


PFCP no UE/TRex:
  --n3-addr $(cidr_ip "$N3_CIDR")
  --remote-peer-addr $(cidr_ip "$CTRL_CIDR")
  --gnb-addr $UE_N3_IP

Log: $LOG_FILE
EOF
