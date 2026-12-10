#!/usr/bin/env bash
# One small probe-ID validation run. Run on node-ue from the repository root,
# with the rebuilt TRex server running and PFCP sessions present.
#
#   bash experiments/reviewer_campaigns/probe_trace/preflight_probe_trace.sh
#
# Does NOT change the scheduler mode, the schedule or PFCP. It only starts,
# stops and dumps the TasQueue trace (brief worker pauses between runs) and
# sends PPS x TOTAL probes per QFI. Exit status is the joiner's verdict.

set -euo pipefail

PPS="${PPS:-100}"
TOTAL="${TOTAL:-100}"
PHASE_STREAMS="${PHASE_STREAMS:-1}"
CAPACITY="${CAPACITY:-65536}"
RETURN_IF="${RETURN_IF:-enp8s0np0}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/tas_upf_campaign}"
UPF_HOST="${UPF_HOST:-ubuntu@10.30.30.1}"
UPF_REPO="${UPF_REPO:-Agentic-B5G-QoS-TSN}"   # relative to the UPF home
TREX_SCRIPTS="${TREX_SCRIPTS:-$HOME/trex-ptp-source/scripts}"

ts="$(date -u +%Y%m%dT%H%M%SZ)"
name="probe_preflight_${ts}"
out="results/probe_trace/${name}"
upf_prefix="/tmp/tas-trace/${name}"
upf() { ssh -i "$SSH_KEY" -o BatchMode=yes "$UPF_HOST" "$@"; }

[[ -f fabric/capture_probes.py ]] || { echo "run from the repository root" >&2; exit 2; }
[[ ! -e "$out" ]] || { echo "$out exists" >&2; exit 2; }
mkdir -p "$out"
exec > >(tee -a "$out/preflight.log") 2>&1

tcpdump_pid=""
trace_started=0
cleanup() {
  if [[ -n "$tcpdump_pid" ]] && sudo -n kill -0 "$tcpdump_pid" 2>/dev/null; then
    sudo -n kill -INT "$tcpdump_pid" || true
  fi
  if [[ "$trace_started" == 1 ]]; then
    upf "bash $UPF_REPO/upf/tas-trace.sh stop" >/dev/null || true
  fi
}
trap cleanup EXIT

echo "== context"
{
  echo "ue_host=$(hostname -s) upf_host=$(upf hostname -s)"
  echo "ue_git=$(git rev-parse HEAD) upf_git=$(upf "git -C $UPF_REPO rev-parse HEAD")"
  echo "ue_clock_services=$(systemctl is-active tas-phc2sys tas-phc2sys-return | tr '\n' ' ')"
  echo "upf_clock_service=$(upf 'systemctl is-active tas-phc2sys')"
  echo "upf_image=$(upf "sudo -n docker inspect bess --format '{{.Config.Image}} {{.Image}}'")"
  echo "pps=$PPS total=$TOTAL phase_streams=$PHASE_STREAMS capacity=$CAPACITY"
} | tee "$out/context.txt"
upf "bash $UPF_REPO/upf/tas-trace.sh snapshot" > "$out/upf_before.snapshot.json"
upf "sudo -n docker exec bess bessctl show module accessRxL4Cksum" \
  > "$out/upf_before.l4cksum.txt" || true

echo "== trace start"
upf "bash $UPF_REPO/upf/tas-trace.sh start $CAPACITY 0" > "$out/trace_start.json"
trace_started=1

echo "== RX capture on $RETURN_IF"
sudo -n tcpdump -ni "$RETURN_IF" -Q in -j adapter_unsynced \
  --time-stamp-precision=nano -w "$out/rx_hw.pcap" 'udp and dst port 9000' \
  2> "$out/tcpdump.stderr" &
tcpdump_pid=$!
sleep 2
sudo -n kill -0 "$tcpdump_pid" || { echo "tcpdump died"; cat "$out/tcpdump.stderr"; exit 1; }

echo "== send probes"
python3 fabric/capture_probes.py --name "$name" --pps "$PPS" --total "$TOTAL" \
  --phase-streams "$PHASE_STREAMS" --tx-only --meta "$out/meta.json"

sleep 2
sudo -n kill -INT "$tcpdump_pid"
wait "$tcpdump_pid" || true
tcpdump_pid=""
cat "$out/tcpdump.stderr"

echo "== trace stop + dump"
upf "bash $UPF_REPO/upf/tas-trace.sh stop" > "$out/trace_stop.json"
trace_started=0
upf "bash $UPF_REPO/upf/tas-trace.sh dump $upf_prefix" > "$out/trace_dump.stdout"
for ext in bin bin.sha256 dump.json snapshot.json; do
  scp -q -i "$SSH_KEY" -o BatchMode=yes "$UPF_HOST:$upf_prefix.$ext" "$out/trace.$ext"
done
(cd "$out" && sed "s#$upf_prefix.bin#trace.bin#" trace.bin.sha256 | sha256sum -c -)
upf "sudo -n docker exec bess bessctl show module accessRxL4Cksum" \
  > "$out/upf_after.l4cksum.txt" || true

echo "== TX capture"
tx=""
for cand in "$TREX_SCRIPTS/tmp/$name.pcapng" "/tmp/$name.pcapng"; do
  if sudo -n test -f "$cand"; then tx="$cand"; break; fi
done
[[ -n "$tx" ]] || { echo "TRex capture $name.pcapng not found"; exit 1; }
sudo -n cp "$tx" "$out/tx.pcapng"
sudo -n chown "$(id -u):$(id -g)" "$out/tx.pcapng" "$out/rx_hw.pcap"
sha256sum "$out"/tx.pcapng "$out"/rx_hw.pcap "$out"/trace.bin > "$out/SHA256SUMS"

echo "== join + validate"
python3 experiments/reviewer_campaigns/probe_trace/join_probe_trace.py \
  --tx "$out/tx.pcapng" --rx "$out/rx_hw.pcap" --trace "$out/trace.bin" \
  --meta "$out/meta.json" --snapshot "$out/trace.snapshot.json" --out "$out"
