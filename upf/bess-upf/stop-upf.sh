#!/usr/bin/env bash
set -Eeuo pipefail
sudo docker rm -f pfcpiface bess-routectl bess 2>/dev/null || true
