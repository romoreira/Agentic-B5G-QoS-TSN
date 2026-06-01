#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# setup_pfcpsim.sh — create the 4 PFCP sessions against the (new) UPF.
#
# IMPORTANT: this is IDENTICAL in spirit to your existing setup. SliceTAS sits
# AFTER FAR in the pipeline, so PFCP session create/modify (including your
# MBR-modify patch) is UNAFFECTED. Use the same pfcpsim:patched image you built.
#
# Run on the TRex host (which controls PFCP sessions on the UPF).

set -euo pipefail

PFCPSIM_IMAGE="${PFCPSIM_IMAGE:-pfcpsim:patched}"
IFACE="${IFACE:-enp9s0}"
N3_ADDR="${N3_ADDR:-192.168.70.1}"
REMOTE_PEER="${REMOTE_PEER:-192.168.90.1}"
GNB_ADDR="${GNB_ADDR:-192.168.70.2}"
UE_POOL="${UE_POOL:-10.250.0.0/24}"

echo "[1/4] (re)start pfcpsim container"
sudo docker rm -f pfcpsim 2>/dev/null || true
sudo docker run --rm -d --network host --name pfcpsim "$PFCPSIM_IMAGE" \
  -p 12345 --interface "$IFACE"
sleep 2

echo "[2/4] configure + associate"
sudo docker exec pfcpsim pfcpctl -s localhost:12345 service configure \
  --n3-addr "$N3_ADDR" --remote-peer-addr "$REMOTE_PEER"
sudo docker exec pfcpsim pfcpctl -s localhost:12345 service associate

echo "[3/4] create 4 sessions (Gold/Silver/Bronze/Noise)"
sudo docker exec pfcpsim pfcpctl -s localhost:12345 session create \
  --count 4 --baseID 1 --ue-pool "$UE_POOL" --gnb-addr "$GNB_ADDR" \
  --app-filter "udp:any:any:allow:100" \
  --session-mbr-uplink   1000000,1000000,1000000,1000000 \
  --session-mbr-downlink 1000000,1000000,1000000,1000000 \
  --app-mbr-uplink       200000,100000,50000,50000 \
  --app-mbr-downlink     200000,100000,50000,50000

echo "[4/4] done. Online MBR change uses your patched 'session modify' (unchanged):"
echo "  sudo docker exec pfcpsim pfcpctl -s localhost:12345 session modify ..."
