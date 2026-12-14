#!/usr/bin/env bash
# Regenerate every Campaign B table and figure from archived or new runs.
#
#   bash campaigns/B/reproduce.sh                      # all campaigns in results/revision/
#   bash campaigns/B/reproduce.sh DIR [DIR ...]        # explicit campaign directories
#
# With several directories, a block is read from the last directory that has it
# (the archived data: main campaign first, then the rerun of B3, B4 and B7b).
# Output: <last DIR>/analysis/{summary.md, summary_extra.md, tables/, figures/}
set -Eeuo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd -- "$HERE/../.." && pwd)"
cd "$REPO"

if [[ $# -gt 0 ]]; then
  dirs=("$@")
else
  dirs=()
  for d in results/revision/revision_*/; do [[ -d "$d" ]] && dirs+=("${d%/}"); done
fi
[[ ${#dirs[@]} -gt 0 ]] || { echo "no campaign under results/revision/ (run: bash data/fetch.sh)" >&2; exit 1; }

echo "campaigns: ${dirs[*]}"
python3 campaigns/B/revision/analyze_revision.py "${dirs[@]}"
python3 campaigns/B/revision/revision_figures.py "${dirs[@]}"
out="${dirs[${#dirs[@]}-1]}/analysis"
echo
echo "summary : $out/summary.md  $out/summary_extra.md"
echo "tables  : $out/tables/"
echo "figures : $out/figures/"
