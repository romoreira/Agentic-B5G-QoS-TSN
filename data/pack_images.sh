#!/usr/bin/env bash
# Archive the container images listed in docker-images.env for Zenodo.
#
#   bash data/pack_images.sh             # docker save | zstd -> dist/images/, SHA256SUMS-images
#   bash data/pack_images.sh --digests   # only print the repository digests
#
# Run on the node that has the images (node-upf: BESS and PFCP; node-ue: pfcpsim).
# Images that are not present locally are skipped.
set -Eeuo pipefail
REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$REPO/docker-images.env"
OUT="${OUT:-$REPO/dist/images}"
images=("$BESS_TAS_IMAGE" "$BESS_STOCK_IMAGE" "$PFCP_IMAGE" "$PFCPSIM_IMAGE")

for img in "${images[@]}"; do
  if ! sudo docker image inspect "$img" >/dev/null 2>&1; then
    echo "skip (not present): $img" >&2; continue
  fi
  digest="$(sudo docker image inspect "$img" --format '{{join .RepoDigests " "}}')"
  printf '# %-56s %s\n' "$img" "${digest:-<not pushed>}"
  [[ "${1:-}" == "--digests" ]] && continue
  command -v zstd >/dev/null || sudo apt-get install -y zstd
  mkdir -p "$OUT"
  f="$OUT/$(echo "$img" | tr '/:' '__').tar.zst"
  sudo docker save "$img" | zstd -T0 -10 -q -o "$f" --force
  (cd "$OUT" && sha256sum "$(basename "$f")" >> SHA256SUMS-images)
  ls -lh "$f"
done
