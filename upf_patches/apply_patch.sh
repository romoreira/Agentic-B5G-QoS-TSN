#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# apply_patch.sh — insert SliceTAS into a UPF conf tree (Phase 1, passthrough).
#
# Usage:
#   ./apply_patch.sh /path/to/upf/conf
# where /path/to/upf/conf contains up4.bess and upf.jsonc.
#
# Idempotent: re-running detects an existing insertion and does nothing.
# Always makes .orig backups before editing.

set -euo pipefail

CONF_DIR="${1:-}"
if [[ -z "$CONF_DIR" || ! -f "$CONF_DIR/up4.bess" || ! -f "$CONF_DIR/upf.jsonc" ]]; then
  echo "usage: $0 /path/to/upf/conf   (must contain up4.bess and upf.jsonc)" >&2
  exit 1
fi

UP4="$CONF_DIR/up4.bess"
JSONC="$CONF_DIR/upf.jsonc"

# --- backups ---------------------------------------------------------------
cp -n "$UP4"   "$UP4.orig"   || true
cp -n "$JSONC" "$JSONC.orig" || true
echo "[ok] backups: $UP4.orig , $JSONC.orig"

# --- EDIT 1: workers 1 -> 2 -----------------------------------------------
if grep -qE '"workers"[[:space:]]*:[[:space:]]*1' "$JSONC"; then
  sed -i -E 's/("workers"[[:space:]]*:[[:space:]]*)1/\12/' "$JSONC"
  echo "[ok] upf.jsonc: workers set to 2"
elif grep -qE '"workers"[[:space:]]*:[[:space:]]*2' "$JSONC"; then
  echo "[skip] upf.jsonc: workers already 2"
else
  echo "[warn] upf.jsonc: could not find \"workers\": 1 — set it to 2 manually" >&2
fi

# --- EDIT 2: insert sliceTAS in the UL egress (measure_flow=false branch) ---
if grep -q "sliceTAS::SliceTAS" "$UP4"; then
  echo "[skip] up4.bess: SliceTAS already inserted"
else
  # Replace the first occurrence of the UL forward line with the SliceTAS chain.
  # The active branch (measure_flow=false) is:
  #     executeFAR:farForwardUAction \
  #         -> ports[parser.core_ifname].rtr
  python3 - "$UP4" <<'PY'
import sys, re
path = sys.argv[1]
s = open(path).read()

needle = (
    "    executeFAR:farForwardUAction \\\n"
    "        -> ports[parser.core_ifname].rtr\n"
)
repl = (
    "    executeFAR:farForwardUAction \\\n"
    "        -> sliceTAS::SliceTAS("
    "flows=[{'qfi':9,'period_ns':1000000,'deadline_ns':1000000,"
    "'window_ns':1000000,'offset_ns':0}], hyperperiod_ns=1000000, "
    "slot_ns=1000, queue_size=1024, dummy_mode='logical', clock_mode='tsc') \\\n"
    "        -> ports[parser.core_ifname].rtr\n"
    "    sliceTAS.attach_task(wid=1)\n"
)
if needle not in s:
    sys.stderr.write("[warn] up4.bess: UL forward line not found verbatim.\n"
                     "       Apply EDIT 2 from PATCH_INSTRUCTIONS.txt manually.\n")
    sys.exit(2)
s = s.replace(needle, repl, 1)
open(path, "w").write(s)
print("[ok] up4.bess: SliceTAS inserted on the UL egress (wid=1)")
PY
fi

echo "[done] patch applied. Review with: diff -u $UP4.orig $UP4"
