#!/usr/bin/env bash
# Download the archived Campaign B data from Zenodo, verify it and unpack it
# into results/revision/ (repository root).
#
#   bash data/fetch.sh
#   ZENODO_RECORD=<record id> bash data/fetch.sh
set -Eeuo pipefail
REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

ZENODO_RECORD="${ZENODO_RECORD:-ZENODO_DATA_RECORD_ID}"
FILES=(
  tas-upf-campaignB-revision_20261211T131031Z.tar.zst
  tas-upf-campaignB-revision_20261211T200238Z.tar.zst
)
URL="https://zenodo.org/records/${ZENODO_RECORD}/files"
DL="data/downloads"
mkdir -p "$DL"

command -v zstd >/dev/null || { echo "zstd is required (apt install zstd / brew install zstd)" >&2; exit 1; }
curl -fL --retry 3 -o "$DL/SHA256SUMS" "$URL/SHA256SUMS?download=1"
for f in "${FILES[@]}"; do
  [[ -s "$DL/$f" ]] || curl -fL --retry 3 -o "$DL/$f" "$URL/$f?download=1"
done
SHA="sha256sum"; command -v sha256sum >/dev/null || SHA="shasum -a 256"
(cd "$DL" && grep -F -f <(printf '%s\n' "${FILES[@]}") SHA256SUMS | $SHA -c -)
for f in "${FILES[@]}"; do
  echo "unpacking $f"
  zstd -dc "$DL/$f" | tar -xf -
done
ls -d results/revision/revision_*/
echo "next: bash campaigns/B/reproduce.sh"
