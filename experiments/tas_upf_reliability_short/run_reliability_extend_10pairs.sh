#!/usr/bin/env bash
set -Eeuo pipefail

BASE="$HOME/tas-video/tas_upf_tsn_tradeoff_campaign"
OUT="$HOME/Agentic-B5G-QoS-TSN/results/tas_upf_reliability_short_v1"
TMP="/dev/shm/tas_upf_reliability_short"

REF="$HOME/tas-video/encoded/bbb_4k_30s_reference.ts"
VMAF="$HOME/tas-video/tmp/vmaf/libvmaf/build/tools/vmaf"

DURATION=10
K=32

# Exatamente o cenário rho=1.05 que já mostrou vantagem de loss para TAS.
# R_eff=1062.5 Mbps
# total offered = 1115.625 Mbps
# video ~24.044592 Mbps
# critical ~1.648 Mbps
BG_MBPS="1089.932408"

DEADLINE_US=2000

mkdir -p "$OUT"
rm -rf "$TMP"
mkdir -p "$TMP"

CSV="$OUT/runs.csv"
LOG="$OUT/progress.log"

# continuation: preserve existing CSV and progress log

if [[ ! -f "$CSV" ]]; then
echo \
"run_id,mode,rep,critical_sent,critical_rx,critical_loss_pct,critical_deadline_miss_pct,critical_temporal_failure_pct,critical_excess_p99_us,critical_excess_max_us" \
> "$CSV"
fi

cleanup() {
    bash "$BASE/stop-slices-dynamic.sh" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo "============================================================"
echo "SHORT TAS RELIABILITY CAMPAIGN"
echo "============================================================"
echo "K              = $K"
echo "duration       = ${DURATION}s"
echo "rho            = 1.05"
echo "background     = ${BG_MBPS} Mbps"
echo "deadline rel.  = ${DEADLINE_US} us"
echo "additional pairs = 5 (reps 6..10)"
echo "additional runs  = 10"
echo "============================================================"

echo "[PREP] video proxy/manifest"

python3 "$BASE/prepare-video-qfi2.py" \
    --input "$REF" \
    --duration-s "$DURATION" \
    --output-pcap "$TMP/video_tx.pcap" \
    --output-manifest "$TMP/video_manifest.json"

run_one() {
    local mode="$1"
    local rep="$2"

    local rid
    rid=$(printf "reliability__%s__K-32__rho-1p05__rep-%02d" "$mode" "$rep")

    local D="$TMP/$rid"
    mkdir -p "$D"

    echo
    echo "============================================================"
    echo "$rid"
    echo "============================================================"

    echo "[$(date '+%F %T')] START $rid" >> "$LOG"

    # Exatamente o mecanismo PFCP validado pela campanha 160/160.
    if ! bash "$BASE/start-slices-dynamic.sh" "$K"; then
        echo "[WARN] PFCP association failed; restarting pfcpiface..." | tee -a "$LOG"

        ssh -i "$HOME/keys/slice_key"             ubuntu@10.30.30.1             'sudo docker restart pfcpiface'

        sleep 4

        echo "[RETRY] Recreating PFCP sessions..." | tee -a "$LOG"

        bash "$BASE/start-slices-dynamic.sh" "$K"
    fi

    bash "$BASE/configure-tradeoff-mode.sh" \
        "$mode" "$K" 1000 1 4096 125

    # Mesmo seed no par TAS/pass.
    local seed=$((42000 + rep))

    python3 "$BASE/trex-tradeoff-workload.py" \
        --video-pcap "$TMP/video_tx.pcap" \
        --video-manifest "$TMP/video_manifest.json" \
        --duration-s "$DURATION" \
        --critical-pps 1000 \
        --critical-payload-bytes 128 \
        --total-k "$K" \
        --background-mbps "$BG_MBPS" \
        --packet-size 512 \
        --on-ms 20 \
        --off-ms 20 \
        --critical-pcap "$D/critical.pcap" \
        --video-rx-pcap "$D/video_rx.pcap" \
        --output-json "$D/workload.json" \
        --seed "$seed" \
        > "$D/workload.log" 2>&1

    python3 "$BASE/evaluate-tradeoff.py" \
        --critical-pcap "$D/critical.pcap" \
        --critical-expected $((DURATION * 1000)) \
        --critical-relative-deadline-us "$DEADLINE_US" \
        --video-rx-pcap "$D/video_rx.pcap" \
        --video-manifest "$TMP/video_manifest.json" \
        --reference "$REF" \
        --video-budgets-ms 10 \
        --video-vmaf-budget-ms 10 \
        --vmaf-bin "$VMAF" \
        --workdir "$D" \
        --output-json "$D/evaluation.json" \
        > "$D/evaluation.log" 2>&1

    python3 - "$D/evaluation.json" "$CSV" "$rid" "$mode" "$rep" <<'PY'
import csv
import json
import sys

ev, csv_path, rid, mode, rep = sys.argv[1:]

d=json.load(open(ev))
c=d["critical"]

row = [
    rid,
    mode,
    int(rep),
    c["critical_sent_unique"],
    c["critical_rx_unique"],
    c["critical_loss_pct"],
    c["critical_deadline_miss_pct"],
    c["critical_temporal_failure_pct"],
    c["critical_excess_p99_us"],
    c["critical_excess_max_us"],
]

with open(csv_path,"a",newline="") as f:
    csv.writer(f).writerow(row)

print()
print("=== QFI1 RESULT ===")
print("sent             :", c["critical_sent_unique"])
print("received         :", c["critical_rx_unique"])
print("loss %           :", c["critical_loss_pct"])
print("deadline miss %  :", c["critical_deadline_miss_pct"])
print("temporal fail %  :", c["critical_temporal_failure_pct"])
PY

    echo "[$(date '+%F %T')] OK $rid" >> "$LOG"

    # Artefatos pesados não são necessários após extrair a métrica.
    rm -rf "$D"
}

for rep in 6 7 8 9 10; do

    # Alterna a ordem para não favorecer sistematicamente um modo.
    if (( rep % 2 == 1 )); then
        modes=(passthrough tas)
    else
        modes=(tas passthrough)
    fi

    for mode in "${modes[@]}"; do
        run_one "$mode" "$rep"
    done
done

echo
echo "============================================================"
echo "20/20 TOTAL RUNS CONCLUÍDOS"
echo "============================================================"

python3 - "$CSV" <<'PY'
import pandas as pd
import sys

f=sys.argv[1]
d=pd.read_csv(f)

metrics=[
    "critical_loss_pct",
    "critical_deadline_miss_pct",
    "critical_temporal_failure_pct",
]

print("\n=== MÉDIAS ===")

print(
    d.groupby("mode")[metrics]
     .agg(["mean","std","min","max"])
     .round(4)
     .to_string()
)

p=d.pivot(
    index="rep",
    columns="mode",
    values=metrics
)

print("\n=== PARES ===")
print("DELTA = TAS - PASSTHROUGH")
print("NEGATIVO = TAS MELHOR\n")

for m in metrics:
    delta=(
        p[(m,"tas")]
        - p[(m,"passthrough")]
    )

    print(
        f"{m:38s}"
        f" mean={delta.mean():+9.4f}"
        f" median={delta.median():+9.4f}"
        f" TAS_melhor={(delta < 0).sum()}/{len(delta)}"
    )

print("\n=== DETALHE ===")

for rep in sorted(d["rep"].unique()):
    a=d[(d["rep"]==rep)&(d["mode"]=="passthrough")].iloc[0]
    b=d[(d["rep"]==rep)&(d["mode"]=="tas")].iloc[0]

    print(
        f"rep={rep}: "
        f"loss pass={a.critical_loss_pct:.4f}% "
        f"tas={b.critical_loss_pct:.4f}% "
        f"Δ={b.critical_loss_pct-a.critical_loss_pct:+.4f} pp"
    )
PY
