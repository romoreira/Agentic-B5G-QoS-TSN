#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TOPOLOGY_FILE="${FABRIC_TOPOLOGY_CONFIG:-$ROOT_DIR/fabric-topology.env}"
TREX_VERSION="${TREX_VERSION:-v3.08}"
TREX_ROOT="${TREX_ROOT:-/opt/trex}"
TREX_CURRENT="${TREX_CURRENT:-/opt/trex-current}"
TREX_URL="${TREX_URL:-https://trex-tgn.cisco.com/trex/release/${TREX_VERSION}.tar.gz}"

[[ -f "$TOPOLOGY_FILE" ]] || { echo "[ERROR] Missing topology file: $TOPOLOGY_FILE" >&2; exit 1; }
# shellcheck disable=SC1090
source "$TOPOLOGY_FILE"

required=(UE_N3_MAC UE_RET_MAC UPF_N3_MAC UPF_RET_MAC)
for v in "${required[@]}"; do
  [[ -n "${!v:-}" ]] || { echo "[ERROR] Missing $v in $TOPOLOGY_FILE" >&2; exit 1; }
done

norm_mac() { printf '%s\n' "$1" | tr '[:upper:]' '[:lower:]'; }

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

pci_by_iface() {
  ethtool -i "$1" | awk -F': ' '/^bus-info:/ {print $2; exit}' | sed 's/^0000://'
}

mac_yaml() {
  awk -F: '{printf "[0x%s, 0x%s, 0x%s, 0x%s, 0x%s, 0x%s]",$1,$2,$3,$4,$5,$6}' <<<"$1"
}

sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  ca-certificates curl wget tar ethtool pciutils \
  libibverbs1 ibverbs-providers librdmacm1 libmlx5-1 rdma-core \
  libnl-3-200 libnl-route-3-200

sudo modprobe mlx5_core || true
sudo modprobe mlx5_ib || true
sudo modprobe ib_uverbs || true
sudo udevadm settle || true

N3_IFACE="$(iface_by_mac "$UE_N3_MAC" || true)"
RET_IFACE="$(iface_by_mac "$UE_RET_MAC" || true)"
[[ -n "$N3_IFACE" ]] || { echo "[ERROR] UE N3 NIC with MAC $UE_N3_MAC not found" >&2; exit 1; }
[[ -n "$RET_IFACE" ]] || { echo "[ERROR] UE RETURN NIC with MAC $UE_RET_MAC not found" >&2; exit 1; }

N3_PCI="$(pci_by_iface "$N3_IFACE")"
RET_PCI="$(pci_by_iface "$RET_IFACE")"
[[ -n "$N3_PCI" && -n "$RET_PCI" ]] || { echo "[ERROR] Could not resolve PCI addresses" >&2; exit 1; }

sudo mkdir -p "$TREX_ROOT"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

wget --no-cache -O "$tmp/${TREX_VERSION}.tar.gz" "$TREX_URL"
sudo tar -xzf "$tmp/${TREX_VERSION}.tar.gz" -C "$TREX_ROOT"

TREX_DIR="$(sudo find "$TREX_ROOT" -maxdepth 2 -type f -name t-rex-64 -printf '%h\n' | sort | tail -n 1)"
[[ -n "$TREX_DIR" ]] || { echo "[ERROR] t-rex-64 not found after extraction" >&2; exit 1; }
sudo ln -sfn "$TREX_DIR" "$TREX_CURRENT"

cat <<EOF | sudo tee /etc/trex_cfg.yaml >/dev/null
- version: 2
  port_limit: 2
  port_mtu: 1500
  interfaces: ['$N3_PCI', '$RET_PCI']

  port_info:
    - src_mac: $(mac_yaml "$UE_N3_MAC")
      dest_mac: $(mac_yaml "$UPF_N3_MAC")

    - src_mac: $(mac_yaml "$UE_RET_MAC")
      dest_mac: $(mac_yaml "$UPF_RET_MAC")
EOF

# Receiver-capture layout (Campaign B): TRex owns only N3; RETURN stays with
# the Linux kernel so tcpdump can read NIC hardware RX timestamps.
cat <<EOF | sudo tee /etc/trex_cfg-n3-dummy.yaml >/dev/null
- version: 2
  port_limit: 2
  port_mtu: 1500
  interfaces: ['$N3_PCI', 'dummy']

  port_info:
    - src_mac: $(mac_yaml "$UE_N3_MAC")
      dest_mac: $(mac_yaml "$UPF_N3_MAC")

    - src_mac: $(mac_yaml "$UE_RET_MAC")
      dest_mac: $(mac_yaml "$UPF_RET_MAC")
EOF

echo "TRex ${TREX_VERSION} installed."
echo "N3:     $N3_IFACE PCI=$N3_PCI"
echo "RETURN: $RET_IFACE PCI=$RET_PCI"
echo "Config: /etc/trex_cfg.yaml (N3 + RETURN), /etc/trex_cfg-n3-dummy.yaml (N3 only)"
echo
echo "Server:  cd $TREX_CURRENT && sudo ./t-rex-64 -i --stl --no-ofed-check"
echo "Console: cd $TREX_CURRENT && ./trex-console"
