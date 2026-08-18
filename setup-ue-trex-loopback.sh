#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

# setup-ue-trex-loopback.sh
#
# UE para topologia FABRIC loopback:
#
#   TRex / N3  ->  OMEC BESS-UPF  ->  RETURN  ->  UE
#
# Não há MEC.
# A interface UE_RET recebe o pacote IP após o decapsulation GTP-U.
#
# Três perfis lógicos são preparados: slice1, slice2 e slice3.
# Por padrão, somente slice1 é criada para o primeiro teste.
#
# IMPORTANTE:
# Execute este setup antes de entregar a porta N3 ao DPDK/TRex.

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LAB_DIR="${LAB_DIR:-$ROOT_DIR/pfcpsim-trex-lab}"
IMAGE="${IMAGE:-moreirar/pfcpsim:patched}"

PFCP_PORT="${PFCP_PORT:-8805}"
GRPC_PORT="${GRPC_PORT:-54321}"

log() {
    printf '\n[%s] %s\n' "$(date '+%F %T')" "$*"
}

die() {
    echo "[ERRO] $*" >&2
    exit 1
}

norm_mac() {
    printf '%s\n' "$1" | tr '[:upper:]' '[:lower:]'
}

find_topology_config() {
    local candidate

    if [[ -n "${FABRIC_TOPOLOGY_CONFIG:-}" ]]; then
        [[ -f "$FABRIC_TOPOLOGY_CONFIG" ]] ||
            die "FABRIC_TOPOLOGY_CONFIG não existe: $FABRIC_TOPOLOGY_CONFIG"
        printf '%s\n' "$FABRIC_TOPOLOGY_CONFIG"
        return
    fi

    for candidate in \
        "$ROOT_DIR/fabric-topology.env" \
        "$ROOT_DIR/config/fabric-topology.env" \
        "$HOME/NetAIAPP-Adaptive-Cloud-Game/fabric-topology.env" \
        "$HOME/fabric-topology.env"
    do
        if [[ -f "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return
        fi
    done

    die "fabric-topology.env não encontrado"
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
    local role="$1"
    local configured="$2"
    local expected_mac="$3"
    local actual found

    if [[ -e "/sys/class/net/$configured" ]]; then
        actual="$(cat "/sys/class/net/$configured/address")"
        if [[ "$(norm_mac "$actual")" == "$(norm_mac "$expected_mac")" ]]; then
            printf '%s\n' "$configured"
            return
        fi
    fi

    found="$(iface_by_mac "$expected_mac" || true)"
    [[ -n "$found" ]] ||
        die "$role: interface com MAC $expected_mac não encontrada"

    printf '%s\n' "$found"
}

TOPOLOGY_CONFIG="$(find_topology_config)"
# shellcheck disable=SC1090
source "$TOPOLOGY_CONFIG"

required_config_vars=(
    UE_N3_CIDR UE_N3_IP UE_N3_IFACE UE_N3_MAC
    UE_RET_CIDR UE_RET_IP UE_RET_IFACE UE_RET_MAC
    UE_CTRL_CIDR UE_CTRL_IP UE_CTRL_IFACE UE_CTRL_MAC
    UPF_N3_IP UPF_N3_MAC
    UPF_RET_IP UPF_RET_MAC
    UPF_CTRL_IP
)

for var_name in "${required_config_vars[@]}"; do
    [[ -n "${!var_name:-}" ]] ||
        die "Variável obrigatória ausente em $TOPOLOGY_CONFIG: $var_name"
done

UE_N3_IFACE="$(resolve_iface N3 "$UE_N3_IFACE" "$UE_N3_MAC")"
UE_RET_IFACE="$(resolve_iface RETURN "$UE_RET_IFACE" "$UE_RET_MAC")"
UE_CTRL_IFACE="$(resolve_iface CTRL "$UE_CTRL_IFACE" "$UE_CTRL_MAC")"

[[ "$UE_N3_IFACE" != "$UE_RET_IFACE" ]] ||
    die "N3 e RETURN não podem usar a mesma interface"

[[ "$UE_N3_IFACE" != "$UE_CTRL_IFACE" ]] ||
    die "N3 e CTRL não podem usar a mesma interface"

[[ "$UE_RET_IFACE" != "$UE_CTRL_IFACE" ]] ||
    die "RETURN e CTRL não podem usar a mesma interface"

mkdir -p "$LAB_DIR"
cp -f "$TOPOLOGY_CONFIG" "$LAB_DIR/fabric-topology.env"

log "Topologia"
printf 'Slice FABRIC: %s\n' "${FABRIC_SLICE_NAME:-desconhecido}"
printf 'UE N3:        %s  %s  MAC=%s\n' "$UE_N3_IFACE" "$UE_N3_CIDR" "$UE_N3_MAC"
printf 'UPF N3:       %s  MAC=%s\n' "$UPF_N3_IP" "$UPF_N3_MAC"
printf 'UE RETURN:    %s  %s  MAC=%s\n' "$UE_RET_IFACE" "$UE_RET_CIDR" "$UE_RET_MAC"
printf 'UPF RETURN:   %s  MAC=%s\n' "$UPF_RET_IP" "$UPF_RET_MAC"
printf 'UE CTRL:      %s  %s\n' "$UE_CTRL_IFACE" "$UE_CTRL_CIDR"
printf 'UPF PFCP:     %s:%s\n' "$UPF_CTRL_IP" "$PFCP_PORT"

log "Instalando dependências mínimas"
sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    docker.io \
    ca-certificates \
    curl \
    jq \
    iproute2 \
    iputils-ping \
    tcpdump \
    python3 \
    python3-scapy

sudo systemctl enable --now docker
sudo docker version >/dev/null

log "Configurando as três interfaces do UE"

for pair in \
    "$UE_N3_IFACE|$UE_N3_CIDR" \
    "$UE_RET_IFACE|$UE_RET_CIDR" \
    "$UE_CTRL_IFACE|$UE_CTRL_CIDR"
do
    iface="${pair%%|*}"
    cidr="${pair#*|}"

    sudo ip link set dev "$iface" up
    sudo ip -4 addr replace "$cidr" dev "$iface"
done

ACTUAL_N3_MAC="$(norm_mac "$(cat "/sys/class/net/$UE_N3_IFACE/address")")"
ACTUAL_RET_MAC="$(norm_mac "$(cat "/sys/class/net/$UE_RET_IFACE/address")")"
ACTUAL_CTRL_MAC="$(norm_mac "$(cat "/sys/class/net/$UE_CTRL_IFACE/address")")"

[[ "$ACTUAL_N3_MAC" == "$(norm_mac "$UE_N3_MAC")" ]] ||
    die "MAC N3 divergente"

[[ "$ACTUAL_RET_MAC" == "$(norm_mac "$UE_RET_MAC")" ]] ||
    die "MAC RETURN divergente"

[[ "$ACTUAL_CTRL_MAC" == "$(norm_mac "$UE_CTRL_MAC")" ]] ||
    die "MAC CTRL divergente"

# Vizinhança determinística. Útil antes de a N3 ser entregue ao TRex.
sudo ip neigh replace "$UPF_N3_IP" \
    lladdr "$UPF_N3_MAC" \
    dev "$UE_N3_IFACE" \
    nud permanent

sudo ip neigh replace "$UPF_RET_IP" \
    lladdr "$UPF_RET_MAC" \
    dev "$UE_RET_IFACE" \
    nud permanent

ping -c 2 -W 2 -I "$UE_CTRL_IFACE" "$UPF_CTRL_IP" >/dev/null ||
    die "Sem conectividade PFCP: $UE_CTRL_IP -> $UPF_CTRL_IP"

log "Baixando pfcpsim"
sudo docker pull "$IMAGE"
sudo docker image inspect "$IMAGE" >/dev/null ||
    die "Imagem pfcpsim não disponível: $IMAGE"

log "Gerando configuração de slices"

cat > "$LAB_DIR/slices.env" <<EOF
IMAGE=$IMAGE
PFCP_PORT=$PFCP_PORT
GRPC_PORT=$GRPC_PORT

UE_N3_IFACE=$UE_N3_IFACE
UE_N3_CIDR=$UE_N3_CIDR
UE_N3_IP=$UE_N3_IP
UE_N3_MAC=$UE_N3_MAC

UE_RET_IFACE=$UE_RET_IFACE
UE_RET_CIDR=$UE_RET_CIDR
UE_RET_IP=$UE_RET_IP
UE_RET_MAC=$UE_RET_MAC

UE_CTRL_IFACE=$UE_CTRL_IFACE
UE_CTRL_CIDR=$UE_CTRL_CIDR
UE_CTRL_IP=$UE_CTRL_IP
UE_CTRL_MAC=$UE_CTRL_MAC

UPF_N3_IP=$UPF_N3_IP
UPF_N3_MAC=$UPF_N3_MAC
UPF_RET_IP=$UPF_RET_IP
UPF_RET_MAC=$UPF_RET_MAC
UPF_CTRL_IP=$UPF_CTRL_IP

# Os três perfis têm o MESMO MBR.
# Não há semântica Gold/Silver/Bronze.
SLICE1_BASE_ID=1
SLICE1_UL_TEID=1
SLICE1_DL_TEID=2
SLICE1_QFI=1
SLICE1_UE_POOL=17.0.1.0/24
SLICE1_UE_IP=17.0.1.1
SLICE1_MBR_KBPS=1000000

SLICE2_BASE_ID=11
SLICE2_UL_TEID=11
SLICE2_DL_TEID=12
SLICE2_QFI=2
SLICE2_UE_POOL=17.0.2.0/24
SLICE2_UE_IP=17.0.2.1
SLICE2_MBR_KBPS=1000000

SLICE3_BASE_ID=21
SLICE3_UL_TEID=21
SLICE3_DL_TEID=22
SLICE3_QFI=3
SLICE3_UE_POOL=17.0.3.0/24
SLICE3_UE_IP=17.0.3.1
SLICE3_MBR_KBPS=1000000

TREX_INNER_DPORT=9000
EOF

cat > "$LAB_DIR/start-slices.sh" <<'EOF'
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
        --app-mbr-uplink "$mbr" \
        --app-mbr-downlink "$mbr"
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
EOF

cat > "$LAB_DIR/stop-slices.sh" <<'EOF'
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
EOF

cat > "$LAB_DIR/status-slices.sh" <<'EOF'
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
EOF

cat > "$LAB_DIR/watch-return.sh" <<'EOF'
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
EOF

cat > "$LAB_DIR/capture-return.sh" <<'EOF'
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
EOF

# Um emissor Scapy de um pacote é útil para validar o caminho antes do TRex.
cat > "$LAB_DIR/send-one-slice1.py" <<EOF
#!/usr/bin/env python3
import struct
from scapy.all import Ether, IP, UDP, Raw, sendp

UE_N3_IFACE = "$UE_N3_IFACE"
UE_N3_MAC = "$UE_N3_MAC"
UPF_N3_MAC = "$UPF_N3_MAC"
UE_N3_IP = "$UE_N3_IP"
UPF_N3_IP = "$UPF_N3_IP"

UL_TEID = 1
INNER_SRC = "17.0.1.1"
INNER_DST = "$UE_RET_IP"

inner = (
    IP(src=INNER_SRC, dst=INNER_DST)
    / UDP(sport=12345, dport=9000)
    / Raw(b"TAS-UPF-SLICE1-SMOKE")
)

inner_bytes = bytes(inner)
gtpu = struct.pack("!BBHI", 0x30, 0xFF, len(inner_bytes), UL_TEID)

pkt = (
    Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
    / IP(src=UE_N3_IP, dst=UPF_N3_IP)
    / UDP(sport=2152, dport=2152)
    / Raw(gtpu + inner_bytes)
)

print(
    f"TX GTP-U: {UE_N3_IP} -> {UPF_N3_IP}, "
    f"TEID={UL_TEID}, inner={INNER_SRC} -> {INNER_DST}"
)

sendp(pkt, iface=UE_N3_IFACE, count=1, verbose=False)
EOF

# Perfil STL para o primeiro teste com TRex.
cat > "$LAB_DIR/trex_slice1.py" <<EOF
from trex_stl_lib.api import *
from scapy.all import Ether, IP, UDP, Raw
import argparse
import struct

UE_N3_MAC = "$UE_N3_MAC"
UPF_N3_MAC = "$UPF_N3_MAC"
UE_N3_IP = "$UE_N3_IP"
UPF_N3_IP = "$UPF_N3_IP"

UL_TEID = 1
INNER_SRC = "17.0.1.1"
INNER_DST = "$UE_RET_IP"
INNER_DPORT = 9000


class STLSlice1(object):

    def get_streams(self, tunables, **kwargs):
        parser = argparse.ArgumentParser(
            description="Slice1 GTP-U: UE N3 -> UPF -> UE RETURN"
        )
        parser.add_argument("--pps", type=float, default=1000.0)
        parser.add_argument("--total", type=int, default=10000)
        args = parser.parse_args(tunables)

        inner = (
            IP(src=INNER_SRC, dst=INNER_DST)
            / UDP(sport=12345, dport=INNER_DPORT)
            / Raw(b"TAS-UPF-SLICE1-TREX")
        )

        inner_bytes = bytes(inner)
        gtpu = struct.pack(
            "!BBHI",
            0x30,
            0xFF,
            len(inner_bytes),
            UL_TEID,
        )

        pkt = (
            Ether(src=UE_N3_MAC, dst=UPF_N3_MAC)
            / IP(src=UE_N3_IP, dst=UPF_N3_IP)
            / UDP(sport=2152, dport=2152)
            / Raw(gtpu + inner_bytes)
        )

        return [
            STLStream(
                packet=STLPktBuilder(pkt=pkt),
                mode=STLTXSingleBurst(
                    total_pkts=args.total,
                    pps=args.pps,
                ),
            )
        ]


def register():
    return STLSlice1()
EOF

chmod +x \
    "$LAB_DIR/start-slices.sh" \
    "$LAB_DIR/stop-slices.sh" \
    "$LAB_DIR/status-slices.sh" \
    "$LAB_DIR/watch-return.sh" \
    "$LAB_DIR/capture-return.sh" \
    "$LAB_DIR/send-one-slice1.py"

log "Criando somente slice1 para o primeiro teste"
"$LAB_DIR/start-slices.sh" slice1

cat <<EOF

============================================================
UE / PFCP / TRex loopback preparado
============================================================

Slice inicial:
  nome lógico : slice1
  UE IP       : 17.0.1.1
  UL TEID     : 1
  DL TEID     : 2
  QFI         : 1
  MBR         : 1000000 kbps

Pacote esperado do TRex:

  Ethernet:
    src = $UE_N3_MAC
    dst = $UPF_N3_MAC

  Outer IPv4:
    src = $UE_N3_IP
    dst = $UPF_N3_IP

  UDP:
    2152 -> 2152

  GTP-U:
    TEID = 1

  Inner IPv4:
    src = 17.0.1.1
    dst = $UE_RET_IP

Após o UPF, deve aparecer em:

  $UE_RET_IFACE
  src=17.0.1.1 dst=$UE_RET_IP
  SEM GTP-U.

Arquivos:
  $LAB_DIR/slices.env
  $LAB_DIR/start-slices.sh
  $LAB_DIR/stop-slices.sh
  $LAB_DIR/status-slices.sh
  $LAB_DIR/watch-return.sh
  $LAB_DIR/capture-return.sh
  $LAB_DIR/send-one-slice1.py
  $LAB_DIR/trex_slice1.py

Primeiro smoke test SEM TRex:

  Terminal 1:
    $LAB_DIR/watch-return.sh slice1

  Terminal 2:
    sudo $LAB_DIR/send-one-slice1.py

Depois, com TRex:
  use $LAB_DIR/trex_slice1.py na porta conectada à N3.

Para criar as três sessões:
  $LAB_DIR/start-slices.sh all

============================================================

EOF

