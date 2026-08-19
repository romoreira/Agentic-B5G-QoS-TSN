#!/usr/bin/env bash
set -Eeuo pipefail
IFS=$'\n\t'

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LAB_DIR="$ROOT_DIR/pfcpsim-trex-lab"

cd "$ROOT_DIR"

# Rebuild the UE/PFCP lab files and network state.
./setup-ue-trex-loopback.sh

# IMPORTANT: the OMEC UPF session-QER heuristic uses >= when comparing UL MBR.
# Equal session/app MBR values can cause an application QER to be marked as the
# session QER. Keep the application MBR one kbps below the session MBR so QER 0
# remains the session QER and appQERLookup writes the intended QFI metadata.
sed -i \
  's/--app-mbr-uplink "\$mbr"/--app-mbr-uplink "$((mbr - 1))"/; s/--app-mbr-downlink "\$mbr"/--app-mbr-downlink "$((mbr - 1))"/' \
  "$LAB_DIR/start-slices.sh"

if ! grep -Fq -- '--app-mbr-uplink "$((mbr - 1))"' "$LAB_DIR/start-slices.sh"; then
  echo "[ERROR] Failed to apply the application-MBR QER fix." >&2
  exit 1
fi

# setup-ue-trex-loopback.sh creates slice1 as a smoke-test session. Replace it
# with the three-session experiment state after applying the QER fix.
"$LAB_DIR/stop-slices.sh" all || true
"$LAB_DIR/start-slices.sh" all

echo
printf '%s\n' \
  'UE/PFCP side ready.' \
  'Expected sessions:' \
  '  class 1: baseID/UL-TEID=1,  QFI=1, UE=17.0.1.1' \
  '  class 2: baseID/UL-TEID=11, QFI=2, UE=17.0.2.1' \
  '  class 3: baseID/UL-TEID=21, QFI=3, UE=17.0.3.1'
