#!/usr/bin/env bash
set -Eeuo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

while true; do
    clear
    python3 "$HERE/campaign_runner.py" status || true
    echo
    echo "Atualiza a cada 2 s. Ctrl+C encerra apenas o monitor."
    sleep 2
done
