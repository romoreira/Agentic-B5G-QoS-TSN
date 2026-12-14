#!/usr/bin/env bash
# Package Campaign B results for Zenodo (run on node-ue).
#
#   bash data/pack_dataset.sh [CAMPAIGN_DIR ...]
#
# Default: every results/revision/revision_* directory. Packet captures
# (*.pcap, *.pcapng) are excluded: their timestamps are already extracted per
# probe into packets.csv, which is what the analysis reads. Output in dist/:
# one .tar.zst per campaign (paths start at results/revision/), SHA256SUMS.
set -Eeuo pipefail
REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
command -v zstd >/dev/null || sudo apt-get install -y zstd
OUT="${OUT:-$REPO/dist}"
mkdir -p "$OUT"

if [[ $# -gt 0 ]]; then dirs=("$@"); else
  mapfile -t dirs < <(ls -d results/revision/revision_*/ | sed 's#/$##' | sort); fi

for d in "${dirs[@]}"; do
  name="tas-upf-campaignB-$(basename "$d").tar.zst"
  echo "packing $d -> dist/$name"
  tar --exclude='*.pcap' --exclude='*.pcapng' --exclude='*.pid' --exclude='STOP' \
      -cf - "$d" | zstd -T0 -10 -q -o "$OUT/$name" --force
  ls -lh "$OUT/$name"
done
(cd "$OUT" && sha256sum tas-upf-campaignB-*.tar.zst > SHA256SUMS && cat SHA256SUMS)
