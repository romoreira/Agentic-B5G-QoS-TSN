# SliceTAS Technical Validation Report

**Repository context:** `~/Agentic-B5G-QoS-TSN/tsn/upf`  
**Experiment family:** SliceTAS, KeepON-inspired logical calendar ring for UPF egress scheduling  
**Final validated campaign:** `results/slicetas_20260602_003952`  
**Traffic generator:** TRex host at `ubuntu@192.168.90.2`  
**UPF host:** BESS-UPF with DPDK and Mellanox mlx5 PMD support

---

## 1. Purpose of this report

This report documents the engineering and validation path used to turn a BESS-UPF datapath into a SliceTAS-enabled UPF egress scheduler. It describes what was changed, how the experiment directory is organized, how traffic is generated and captured, how the campaign is executed, and how to interpret the results.

The goal is not to claim that SliceTAS reduces classical inter-arrival jitter. The validated behavior is more precise:

> SliceTAS imposes a cyclic temporal structure by class at the N6 receiver. It converts a phase-unstructured UPF output into a phase-aligned, time-gated output where packets from each configured class arrive inside their intended calendar window.

This distinction matters because a time-gated scheduler naturally creates bursts inside windows and gaps between windows. Therefore, inter-arrival standard deviation may increase even when temporal conformance improves dramatically.

---

## 2. High-level architecture

The setup uses a TRex traffic generator, a PFCP simulator, BESS-UPF, and a receiver-side capture at the TRex RX port.

```text
TRex TX
  |
  | GTP-U traffic, 4 logical classes
  | TEID 1, 11, 21, 31
  | inner UDP src ports 10001, 10011, 10021, 10031
  v
UPF N3 interface, enp7s0np0
  |
  | BESS-UPF pipeline
  | PDR, FAR, QER, GTP-U decap, executeFAR
  v
SliceTAS at N6 egress
  |
  | class-aware temporal release
  v
UPF N6 interface, enp8s0np0
  |
  v
TRex RX capture
```

The four logical traffic classes are identified after GTP-U decapsulation by the **inner UDP source port**:

| Class | Inner UDP source port | Treatment in final method |
|---|---:|---|
| class1 | 10001 | temporal class, earliest window |
| class2 | 10011 | temporal class, intermediate window |
| class3 | 10021 | temporal class, later window |
| besteffort | 10031 | best effort, outside configured temporal flows |

---

## 3. Relationship with KeepON

SliceTAS is **KeepON-inspired**, not a direct KeepON implementation.

The conceptual parallel is the cyclic calendar. KeepON uses ring position near the NIC/DMA path to control when packets are transmitted. SliceTAS currently implements a **logical calendar ring inside the BESS-UPF egress pipeline**, before the packet reaches the final DPDK/NIC transmission path.

The validated question was:

> Does a software-level logical calendar ring at the UPF egress survive the downstream DPDK, PMD, NIC, and wire path enough to be visible at the N6 receiver?

The final campaign indicates that it does. B0, B1, and B2 remain near random phase conformance, around 24%, whereas the calendar-ring method reaches 99.46% phase-aligned conformance.

What SliceTAS is similar to:

- cyclic time windows,
- class-specific release opportunities,
- explicit temporal shaping,
- receiver-visible temporal structure.

What SliceTAS is not yet:

- a physical NIC ring scheduler,
- a DMA-descriptor-level mechanism,
- a dummy-frame physical ring implementation,
- a hardware TSN implementation.

---

## 4. Main files changed or created

### 4.1 BESS plugin files

The SliceTAS plugin is implemented under the BESS tree.

```text
~/Agentic-B5G-QoS-TSN/tsn/bess/plugins/slice_tas/
```

Important files:

```text
plugins/slice_tas/protobuf/slice_tas_msg.proto
plugins/slice_tas/modules/slice_tas.h
plugins/slice_tas/modules/slice_tas.cc
```

#### `slice_tas_msg.proto`

The protobuf configuration was extended to support per-flow source-port classification and runtime modes.

Key concepts added or used:

```protobuf
message Flow {
  uint32 qfi         = 1;
  uint64 period_ns   = 2;
  uint64 deadline_ns = 3;
  uint64 window_ns   = 4;
  uint64 offset_ns   = 5;
  uint32 src_port    = 6;
}

message SliceTASArg {
  repeated Flow flows      = 1;
  uint64 hyperperiod_ns    = 2;
  uint64 slot_ns           = 3;
  uint32 queue_size        = 4;
  string dummy_mode        = 5;
  string clock_mode        = 6;
  bool passthrough         = 8;
}
```

Purpose:

- `src_port` maps inner UDP traffic classes to SliceTAS queues.
- `passthrough=true` creates a module-insertion baseline.
- `passthrough=false` enables queueing and calendar-based draining.

#### `slice_tas.h`

The module header was extended to include:

- metadata attribute IDs for `qfi` and `src_port`,
- per-flow source-port configuration,
- queue pointers for temporal flows,
- best-effort queue,
- counters for validation and debugging.

Important state variables and counters include:

```cpp
int qfi_attr_id_;
int src_port_attr_id_;

uint32_t flow_qfi_[kMaxCriticalFlows];
uint32_t flow_src_port_[kMaxCriticalFlows];
struct llring *flow_q_[kMaxCriticalFlows];
struct llring *be_q_;
```

Counters added for validation:

```text
seen
fwd
enq
deq
drop
crit_enq
be_enq
crit_deq
be_deq
rel
crit_wait
crit_escape
be_in_crit
crit_drop
be_drop
max_crit_q
max_be_q
src10001
src10011
src10021
src10031
src_other
src_missing
last_src
last_src_swap
```

These counters were essential to verify that:

- the four internal UDP source ports were visible after decapsulation,
- three configured ports were classified as temporal traffic,
- the fourth port was classified as best effort,
- critical traffic was released only inside the calendar windows,
- best effort did not leak into critical windows,
- no SliceTAS internal drop occurred during validated runs.

#### `slice_tas.cc`

The implementation was extended in phases.

Main behaviors implemented:

1. **Phase 1, passthrough scaffolding**
   - `ProcessBatch()` forwards directly when `passthrough=true`.
   - Used to measure the cost of module insertion without scheduling.

2. **Phase 2, queue/drain skeleton**
   - `ProcessBatch()` enqueues packets.
   - `RunTask()` drains queues.
   - Used to separate queueing overhead from temporal scheduling.

3. **Phase 3, logical calendar ring**
   - `RunTask()` checks the current phase inside the hyperperiod.
   - Temporal classes are released only during their configured windows.
   - Best effort is released outside critical windows.
   - Counters record held packets, released packets, escapes, and queue occupancy.

4. **Source-port classification**
   - Packets are classified by inner UDP `src_port` after decapsulation.
   - Endianness was handled by checking both raw and swapped source-port values.

Core classifier concept:

```cpp
auto match_port = [&](uint16_t expected) -> bool {
  return src_port == expected || src_port_swapped == expected;
};

for (size_t f = 0; f < n_flows_; f++) {
  if (flow_src_port_[f] != 0 &&
      (src_port == flow_src_port_[f] ||
       src_port_swapped == flow_src_port_[f])) {
    dst = flow_q_[f];
    critical_match = true;
    break;
  }
}
```

QFI remains present as a fallback, but the validated campaign uses `src_port` as the reliable class key.

---

### 4.2 UPF BESS pipeline configuration

File:

```text
~/Agentic-B5G-QoS-TSN/tsn/upf/conf/up4.bess
```

The SliceTAS module was inserted in the uplink forwarding path after `executeFAR` and before the N6 routing module.

Final method configuration:

```python
-> sliceTAS::SliceTAS(flows=[
    {'qfi':0,'src_port':10001,'period_ns':1000000,'deadline_ns':250000,'window_ns':200000,'offset_ns':0},
    {'qfi':0,'src_port':10011,'period_ns':1000000,'deadline_ns':500000,'window_ns':250000,'offset_ns':200000},
    {'qfi':0,'src_port':10021,'period_ns':1000000,'deadline_ns':750000,'window_ns':250000,'offset_ns':450000}
], hyperperiod_ns=1000000, slot_ns=10000, queue_size=65536, dummy_mode='logical', clock_mode='tsc', passthrough=False) \
-> ports[parser.core_ifname].rtr
sliceTAS.attach_task(wid=1)
```

The final schedule is:

| Traffic | Source port | Window start | Window end | Role |
|---|---:|---:|---:|---|
| class1 | 10001 | 0 us | 200 us | temporal |
| class2 | 10011 | 200 us | 450 us | temporal |
| class3 | 10021 | 450 us | 700 us | temporal |
| besteffort | 10031 | 700 us | 1000 us | best effort |

Best effort is not included in `flows`. It is sent through the best-effort queue and should not transmit during critical windows.

---

### 4.3 UPF Dockerfile

File:

```text
~/Agentic-B5G-QoS-TSN/tsn/upf/Dockerfile
```

The Dockerfile was modified to support Mellanox mlx5 runtime dependencies and DPDK PMDs.

Key changes:

- Added runtime package:

```dockerfile
libmlx5-1
```

- Added mlx5 PMDs to the selected DPDK plugin list:

```bash
librte_common_mlx5
librte_net_mlx5
```

This was necessary because the BESS image uses `-d /opt/bess/lib/dpdk-pmds` and only PMDs symlinked into that directory are loaded by EAL.

Validation command:

```bash
sudo docker run --rm \
  --entrypoint /bin/bash \
  upf-bess:slicetas \
  -lc '
find /usr /usr/local /opt -name "libmlx5.so*" -o -name "libibverbs.so*" 2>/dev/null | sort
find /opt/bess/lib/dpdk-pmds -iname "*mlx5*" -print | sort
ldd /usr/local/lib/x86_64-linux-gnu/librte_net_mlx5.so | grep -E "mlx5|ibverbs|not found" || true
'
```

Expected result:

```text
libmlx5.so.1 present
libibverbs.so.1 present
librte_common_mlx5 linked
librte_net_mlx5 linked
no "not found" dependency
```

---

### 4.4 Campaign runner

File created:

```text
~/Agentic-B5G-QoS-TSN/tsn/upf/experiments/slicetas_campaign/run_campaign.sh
```

Purpose:

- starts the correct BESS image for each condition,
- loads the BESS-UPF pipeline,
- starts `route_control.py`,
- restarts `pfcpiface`,
- recreates PFCP sessions from the TRex host,
- runs TRex traffic remotely,
- captures RX packets at the TRex receiver,
- stores all outputs in a structured results directory,
- avoids copying PCAPs to prevent disk growth,
- writes a campaign-level `summary.csv`.

Important campaign variables:

```bash
TREX_HOST=ubuntu@192.168.90.2
TREX_TOOLKIT=/home/ubuntu/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit
SSH_KEY=/home/ubuntu/.ssh/trex_campaign_ed25519

B0_IMAGE=upf-bess:2.4.2-dev-mlx5
B1_IMAGE=upf-bess:exp-phase1
B2_IMAGE=upf-bess:exp-phase2
M_IMAGE=upf-bess:slicetas

CONDITIONS="B0 B1 B2 M"
REPS=10
DURATION=60
DT=1.0
CAPTURE_LIMIT=50000
COPY_RX_PCAP=0
DELETE_REMOTE_PCAP=1
```

The final campaign used 4 conditions, 10 repetitions each, 60 seconds per run.

---

### 4.5 SSH robustness fix

The first complete campaign attempt stopped early because SSH authentication to the TRex host failed during PFCP session setup.

Observed failure:

```text
ubuntu@192.168.90.2: Permission denied (publickey).
```

Fix:

- create a dedicated SSH key,
- use `BatchMode=yes`,
- use `IdentitiesOnly=yes`,
- run SSH preflight before the campaign starts,
- retry `setup_pfcpsim.sh` up to 5 times.

Dedicated key:

```bash
ssh-keygen -t ed25519 \
  -f ~/.ssh/trex_campaign_ed25519 \
  -N "" \
  -C "upf-to-trex-campaign"

ssh-copy-id -i ~/.ssh/trex_campaign_ed25519.pub ubuntu@192.168.90.2
```

Preflight:

```bash
ssh -i ~/.ssh/trex_campaign_ed25519 \
  -o BatchMode=yes \
  -o IdentitiesOnly=yes \
  -o ConnectTimeout=10 \
  ubuntu@192.168.90.2 'hostname; whoami; date'
```

Campaign runner SSH options:

```bash
SSH_KEY="${SSH_KEY:-}"
SSH_COMMON_OPTS="${SSH_COMMON_OPTS:--o BatchMode=yes -o StrictHostKeyChecking=no -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ConnectTimeout=10}"

if [ -n "$SSH_KEY" ]; then
  SSH_OPTS="-i $SSH_KEY -o IdentitiesOnly=yes $SSH_COMMON_OPTS"
else
  SSH_OPTS="$SSH_COMMON_OPTS"
fi
```

PFCP setup retry:

```bash
setup_pfcp_sessions() {
  local outdir="$1"

  echo "[TRex] Recreating PFCP sessions"
  : > "$outdir/setup_pfcpsim.log"

  local attempt
  for attempt in 1 2 3 4 5; do
    echo "[TRex] setup_pfcpsim attempt $attempt" >> "$outdir/setup_pfcpsim.log"

    if ssh $SSH_OPTS "$TREX_HOST" "
      set -e
      cd '$TREX_TOOLKIT'
      ./setup_pfcpsim.sh
    " >> "$outdir/setup_pfcpsim.log" 2>&1; then
      echo "[TRex] setup_pfcpsim succeeded on attempt $attempt" >> "$outdir/setup_pfcpsim.log"
      return 0
    fi

    echo "[TRex] setup_pfcpsim failed on attempt $attempt" >> "$outdir/setup_pfcpsim.log"
    sleep 5
  done

  echo "[TRex] setup_pfcpsim failed after 5 attempts" >> "$outdir/setup_pfcpsim.log"
  return 1
}
```

---

### 4.6 TRex receiver capture script

File created on TRex host:

```text
~/tsn/test-upf/run_trex_dynamic_4slice_rxcap.py
```

Purpose:

- use the existing 4-slice dynamic TRex traffic model,
- generate the same four GTP-U flows as the previous toolkit,
- capture packets at TRex RX port 1,
- write a temporary PCAP,
- convert the PCAP to `rx_packets.csv`,
- classify received packets by inner UDP source port.

Important output fields in `rx_packets.csv`:

```csv
idx,ts,rel_ts,src_ip,dst_ip,udp_sport,udp_dport,class_name,length
```

Class mapping:

```python
PORT_TO_CLASS = {
    10001: "class1",
    10011: "class2",
    10021: "class3",
    10031: "besteffort",
}
```

Important operational fix:

The first version used `client.reset()` while RX capture was active. This invalidated capture IDs in some TRex STL versions. The fix was to avoid reset during capture and use `remove_all_streams()` instead.

Corrected logic:

```python
client.stop(ports=[args.tx_port])
try:
    client.remove_all_streams(ports=[args.tx_port])
except Exception:
    client.reset(ports=[args.tx_port])
client.add_streams(streams=streams, ports=[args.tx_port])
client.start(ports=[args.tx_port], duration=args.dt)
```

PCAP handling:

- PCAP is generated only temporarily on the TRex host.
- PCAP is converted into CSV.
- Campaign runner deletes the remote PCAP after conversion.
- PCAP is not copied to the UPF host unless `COPY_RX_PCAP=1`.

This avoids disk growth during long campaigns.

---

## 5. Docker images and experimental conditions

Four images were used in the final campaign.

| Condition | Docker image | Description |
|---|---|---|
| B0 | `upf-bess:2.4.2-dev-mlx5` | stock BESS-UPF with mlx5 PMD support, no SliceTAS |
| B1 | `upf-bess:exp-phase1` | SliceTAS inserted, passthrough mode |
| B2 | `upf-bess:exp-phase2` | SliceTAS queue/drain baseline, no configured temporal flows |
| M | `upf-bess:slicetas` | SliceTAS calendar ring, 3 temporal classes plus best effort |

Validation before launching:

```bash
for img in \
  upf-bess:2.4.2-dev-mlx5 \
  upf-bess:exp-phase1 \
  upf-bess:exp-phase2 \
  upf-bess:slicetas
do
  echo "checking $img"
  sudo docker image inspect "$img" >/dev/null || echo "MISSING $img"
done
```

Expected result:

```text
checking upf-bess:2.4.2-dev-mlx5
checking upf-bess:exp-phase1
checking upf-bess:exp-phase2
checking upf-bess:slicetas
```

No `MISSING` line should appear.

---

## 6. How B1 and B2 were created

### 6.1 Save the final M configuration

Before creating baselines:

```bash
cd ~/Agentic-B5G-QoS-TSN/tsn/upf
cp conf/up4.bess conf/up4.bess.save-before-baseline-tags
```

### 6.2 B1, SliceTAS passthrough baseline

B1 keeps SliceTAS in the pipeline but disables scheduling.

```bash
python3 - <<'PY'
from pathlib import Path

p = Path("conf/up4.bess")
s = p.read_text()
s = s.replace("passthrough=False", "passthrough=True", 1)
p.write_text(s)
PY

sudo docker build \
  --no-cache \
  --network=host \
  --progress=plain \
  --target bess \
  -t upf-bess:exp-phase1 \
  .
```

### 6.3 B2, SliceTAS internal queue baseline

B2 keeps the module in non-passthrough mode but removes configured temporal flows.

```bash
cp conf/up4.bess.save-before-baseline-tags conf/up4.bess

python3 - <<'PY'
from pathlib import Path
import re

p = Path("conf/up4.bess")
s = p.read_text()

new_slice = "sliceTAS::SliceTAS(flows=[], hyperperiod_ns=1000000, slot_ns=10000, queue_size=65536, dummy_mode='logical', clock_mode='tsc', passthrough=False)"

s = re.sub(
    r"sliceTAS::SliceTAS\(flows=\[.*?\], hyperperiod_ns=1000000, slot_ns=10000, queue_size=65536, dummy_mode='logical', clock_mode='tsc', passthrough=False\)",
    new_slice,
    s,
    count=1,
    flags=re.DOTALL,
)

p.write_text(s)
PY

sudo docker build \
  --no-cache \
  --network=host \
  --progress=plain \
  --target bess \
  -t upf-bess:exp-phase2 \
  .
```

### 6.4 Restore M after building baselines

```bash
cp conf/up4.bess.save-before-baseline-tags conf/up4.bess

grep -nA8 "sliceTAS::SliceTAS" conf/up4.bess
```

Expected restored configuration includes `src_port` 10001, 10011, and 10021.

---

## 7. Experiment directory structure

Campaign results are stored under:

```text
~/Agentic-B5G-QoS-TSN/tsn/upf/results/<campaign_id>/
```

Final campaign:

```text
results/slicetas_20260602_003952/
```

Directory layout:

```text
results/slicetas_20260602_003952/
├── summary.csv
├── trex_ssh_preflight.log
├── rx_phase_conformance_aligned.csv
├── rx_iat_summary.csv
├── B0/
│   ├── rep_1_seed_1001/
│   │   ├── meta.env
│   │   ├── bess_start.log
│   │   ├── bessctl_run_up4.log
│   │   ├── bess_after_pipeline.txt
│   │   ├── pfcpiface_after_restart.log
│   │   ├── setup_pfcpsim.log
│   │   ├── trex_run.log
│   │   ├── trex_targets.csv
│   │   ├── trex_targets.jsonl
│   │   ├── rx_packets.csv
│   │   ├── upf_before.txt
│   │   └── upf_after.txt
│   └── ...
├── B1/
├── B2/
└── M/
```

Important files:

| File | Meaning |
|---|---|
| `summary.csv` | one line per campaign run, mostly SliceTAS counters |
| `rx_packets.csv` | receiver-side packet timestamps and class labels |
| `trex_targets.csv` | generated traffic targets per step |
| `trex_targets.jsonl` | JSONL version of target traffic model |
| `setup_pfcpsim.log` | PFCP session creation log |
| `upf_before.txt` | BESS module counters before traffic |
| `upf_after.txt` | BESS module counters after traffic |
| `rx_phase_conformance_aligned.csv` | final aligned window-conformance analysis |
| `rx_iat_summary.csv` | inter-arrival summary by condition and class |

There should be no local `rx.pcap` files after a normal campaign.

---

## 8. Running the full campaign

Launch from the UPF repo:

```bash
cd ~/Agentic-B5G-QoS-TSN/tsn/upf
mkdir -p campaign_logs

nohup env \
  TREX_HOST=ubuntu@192.168.90.2 \
  TREX_TOOLKIT=/home/ubuntu/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit \
  SSH_KEY=/home/ubuntu/.ssh/trex_campaign_ed25519 \
  B0_IMAGE=upf-bess:2.4.2-dev-mlx5 \
  B1_IMAGE=upf-bess:exp-phase1 \
  B2_IMAGE=upf-bess:exp-phase2 \
  M_IMAGE=upf-bess:slicetas \
  CONDITIONS="B0 B1 B2 M" \
  REPS=10 \
  DURATION=60 \
  DT=1.0 \
  CAPTURE_LIMIT=50000 \
  COPY_RX_PCAP=0 \
  DELETE_REMOTE_PCAP=1 \
  ./experiments/slicetas_campaign/run_campaign.sh \
  > campaign_logs/b0_b1_b2_m_final_retry_$(date +%Y%m%d_%H%M%S).log 2>&1 &
```

Monitor:

```bash
tail -f campaign_logs/b0_b1_b2_m_final_retry_*.log
```

Check status:

```bash
LATEST=$(ls -td results/slicetas_* | head -1)

echo "campaign=$LATEST"
echo "running_processes=$(pgrep -af run_campaign.sh | wc -l)"
echo "summary_lines=$(wc -l < "$LATEST/summary.csv")"
echo "rx_csv_files=$(find "$LATEST" -name "rx_packets.csv" | wc -l)"
echo "pcap_files=$(find "$LATEST" -name "rx.pcap" | wc -l)"

for c in B0 B1 B2 M; do
  echo "$c $(find "$LATEST/$c" -name "rx_packets.csv" 2>/dev/null | wc -l)"
done
```

Successful final state:

```text
running_processes=0
summary_lines=41
rx_csv_files=40
pcap_files=0
B0 10
B1 10
B2 10
M 10
```

Final observed successful state:

```text
campaign=results/slicetas_20260602_003952
running_processes=0
summary_lines=41
rx_csv_files=40
pcap_files=0
B0 10
B1 10
B2 10
M 10
```

---

## 9. Receiver capture and disk safety

Each run captures up to `CAPTURE_LIMIT` packets on the TRex RX port.

Current campaign value:

```bash
CAPTURE_LIMIT=50000
```

For each run, a temporary PCAP is generated on the TRex host and converted to CSV. The PCAP is then removed by the campaign runner.

Recommended defaults:

```bash
COPY_RX_PCAP=0
DELETE_REMOTE_PCAP=1
```

This preserves:

```text
rx_packets.csv
trex_targets.csv
trex_targets.jsonl
logs
```

and avoids storing large PCAP files across many repetitions.

To verify that no PCAP was copied locally:

```bash
find "$LATEST" -name "rx.pcap" -ls
```

Expected output is empty.

---

## 10. Validation of receiver CSV files

Run:

```bash
LATEST=$(ls -td results/slicetas_* | head -1)

find "$LATEST" -name "rx_packets.csv" -exec sh -c '
  f="$1"
  lines=$(wc -l < "$f")
  c1=$(grep -c class1 "$f" || true)
  c2=$(grep -c class2 "$f" || true)
  c3=$(grep -c class3 "$f" || true)
  be=$(grep -c besteffort "$f" || true)

  if [ "$lines" -lt 1000 ] || [ "$c1" -eq 0 ] || [ "$c2" -eq 0 ] || [ "$c3" -eq 0 ] || [ "$be" -eq 0 ]; then
    echo "BAD $f lines=$lines class1=$c1 class2=$c2 class3=$c3 besteffort=$be"
  else
    echo "OK  $f lines=$lines class1=$c1 class2=$c2 class3=$c3 besteffort=$be"
  fi
' _ {} \;
```

Every run should print `OK`.

---

## 11. Phase-aligned temporal conformance analysis

### 11.1 Why phase alignment is needed

The receiver timestamp `rel_ts=0` is the first captured packet at TRex RX. It is **not synchronized** with the start of the SliceTAS hyperperiod inside BESS.

Therefore, a direct `rel_ts modulo 1 ms` comparison is not valid unless an offset is applied. The analysis searches for the best offset from 0 to 990 us, in 10 us steps, and applies the same procedure to every condition.

This is fair because B0, B1, and B2 also get the best possible offset. If they are not calendarized, their conformance should remain near the expected random baseline.

Expected random baseline:

| Class | Window | Fraction of 1 ms cycle |
|---|---:|---:|
| class1 | 0 to 200 us | 20% |
| class2 | 200 to 450 us | 25% |
| class3 | 450 to 700 us | 25% |
| besteffort | 700 to 1000 us | 30% |

Because the captured packet mix is not exactly uniform across classes, the total expected baseline is around 24% in this campaign.

### 11.2 Analysis script

```bash
cd ~/Agentic-B5G-QoS-TSN/tsn/upf

LATEST=$(ls -td results/slicetas_* | head -1)
export LATEST

python3 - <<'PY'
from pathlib import Path
import csv, os, statistics as st

root = Path(os.environ["LATEST"])
cycle_us = 1000
step_us = 10

windows = {
    "class1": (0, 200),
    "class2": (200, 450),
    "class3": (450, 700),
    "besteffort": (700, 1000),
}

def inside_window(cls, phase_us):
    lo, hi = windows[cls]
    return lo <= phase_us < hi

def score(samples, offset_us):
    ok = 0
    total = 0
    by_ok = {}
    by_total = {}

    for cls, t_us in samples:
        phase = (t_us - offset_us) % cycle_us
        total += 1
        by_total[cls] = by_total.get(cls, 0) + 1
        if inside_window(cls, phase):
            ok += 1
            by_ok[cls] = by_ok.get(cls, 0) + 1

    return ok, total, by_ok, by_total

rows = []

for p in sorted(root.glob("*/*/rx_packets.csv")):
    if p.stat().st_size < 1000:
        continue

    condition, rep = p.relative_to(root).parts[:2]
    samples = []

    with open(p, newline="") as f:
        reader = csv.DictReader(row for row in f if not row.startswith("#"))
        for r in reader:
            cls = r.get("class_name")
            if cls not in windows:
                continue
            try:
                t_us = float(r["rel_ts"]) * 1e6
            except Exception:
                continue
            samples.append((cls, t_us))

    best = None
    for offset in range(0, cycle_us, step_us):
        ok, total, by_ok, by_total = score(samples, offset)
        ratio = ok / total if total else 0
        if best is None or ratio > best[0]:
            best = (ratio, offset, ok, total, by_ok, by_total)

    ratio, offset, ok, total, by_ok, by_total = best

    rows.append({
        "condition": condition,
        "rep": rep,
        "best_offset_us": offset,
        "total_conformance_pct": ratio * 100,
        "n": total,
        "class1_pct": 100 * by_ok.get("class1", 0) / by_total.get("class1", 1),
        "class2_pct": 100 * by_ok.get("class2", 0) / by_total.get("class2", 1),
        "class3_pct": 100 * by_ok.get("class3", 0) / by_total.get("class3", 1),
        "besteffort_pct": 100 * by_ok.get("besteffort", 0) / by_total.get("besteffort", 1),
    })

out = root / "rx_phase_conformance_aligned.csv"
with open(out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=[
        "condition", "rep", "best_offset_us", "total_conformance_pct", "n",
        "class1_pct", "class2_pct", "class3_pct", "besteffort_pct"
    ])
    w.writeheader()
    w.writerows(rows)

print("Wrote", out)
print("=== grouped phase conformance ===")

groups = {}
for r in rows:
    groups.setdefault(r["condition"], []).append(r["total_conformance_pct"])

for cond in sorted(groups):
    vals = groups[cond]
    print(f"{cond} reps={len(vals)} mean={sum(vals)/len(vals):.2f}% std={st.pstdev(vals):.2f}% min={min(vals):.2f}% max={max(vals):.2f}%")
PY
```

### 11.3 Final observed phase-conformance result

Final campaign output:

```text
B0 reps=10 mean=23.74% std=0.21% min=23.29% max=24.09%
B1 reps=10 mean=23.74% std=0.20% min=23.32% max=24.12%
B2 reps=10 mean=23.78% std=0.20% min=23.40% max=24.13%
M  reps=10 mean=99.46% std=0.18% min=99.17% max=99.69%
```

Interpretation:

- B0 is phase-unstructured.
- B1 remains phase-unstructured.
- B2 remains phase-unstructured.
- M is strongly phase-structured.

This rules out two alternative explanations:

1. The effect is not caused merely by inserting a module.
2. The effect is not caused merely by queueing packets.

The effect comes from the calendar-ring temporal release logic.

---

## 12. Inter-arrival analysis

### 12.1 Purpose

Inter-arrival metrics show whether a condition produces a smooth continuous stream or a burst/gap pattern. Since the calendar ring is time-gated, it is expected to increase inter-arrival variability.

### 12.2 Final observed grouped inter-arrival result

Final campaign output:

```text
B0 besteffort reps=10 std_avg=6.767us p95_avg=41.700us p99_avg=45.000us max_avg=186.300us
B0 class1     reps=10 std_avg=6.184us p95_avg=20.600us p99_avg=23.700us max_avg=176.000us
B0 class2     reps=10 std_avg=5.833us p95_avg=31.200us p99_avg=34.300us max_avg=185.700us
B0 class3     reps=10 std_avg=6.435us p95_avg=64.500us p99_avg=67.200us max_avg=209.000us

B1 besteffort reps=10 std_avg=7.289us p95_avg=41.900us p99_avg=45.100us max_avg=226.100us
B1 class1     reps=10 std_avg=6.553us p95_avg=20.600us p99_avg=23.700us max_avg=213.900us
B1 class2     reps=10 std_avg=6.078us p95_avg=31.300us p99_avg=34.400us max_avg=219.900us
B1 class3     reps=10 std_avg=7.165us p95_avg=64.600us p99_avg=67.300us max_avg=240.500us

B2 besteffort reps=10 std_avg=7.358us p95_avg=41.600us p99_avg=45.200us max_avg=234.600us
B2 class1     reps=10 std_avg=6.272us p95_avg=20.400us p99_avg=23.900us max_avg=219.800us
B2 class2     reps=10 std_avg=6.368us p95_avg=31.000us p99_avg=34.559us max_avg=227.700us
B2 class3     reps=10 std_avg=7.535us p95_avg=64.300us p99_avg=67.800us max_avg=253.400us

M  besteffort reps=10 std_avg=127.233us p95_avg=41.420us p99_avg=728.940us max_avg=805.500us
M  class1     reps=10 std_avg=91.133us  p95_avg=17.100us p99_avg=813.900us max_avg=913.300us
M  class2     reps=10 std_avg=112.789us p95_avg=28.100us p99_avg=768.100us max_avg=855.300us
M  class3     reps=10 std_avg=175.930us p95_avg=550.310us p99_avg=798.242us max_avg=846.200us
```

Interpretation:

- B0, B1, and B2 are similar in classical inter-arrival smoothness.
- M is much more variable in inter-arrival time.
- This is expected because M holds packets until their calendar windows and releases them in bursts.
- Therefore, the main result should not be described as jitter reduction.
- The main result is receiver-visible temporal conformance.

---

## 13. Final technical interpretation

The final campaign supports the following technical interpretation.

B0, B1, and B2 produce smooth but phase-unstructured traffic at the receiver. Their aligned phase conformance stays near 24%, which is close to the expected baseline for packets spread across the 1 ms cycle.

The calendar-ring method M produces a very different receiver-visible pattern. It reaches 99.46% phase-aligned conformance, which means that almost all captured packets arrive inside the expected class-specific window after correcting for the unknown receiver-to-scheduler phase offset.

The inter-arrival table confirms that the method is not simply smoothing traffic. Instead, it creates bursts inside windows and gaps outside windows. This is consistent with gated transmission.

The cleanest conclusion is:

> SliceTAS does not primarily reduce classical inter-arrival jitter. It imposes a cyclic temporal structure by class at the UPF N6 receiver. B0, B1, and B2 remain phase-unstructured, whereas the calendar-ring method achieves near-perfect phase-aligned conformance.

---

## 14. What to avoid claiming

Avoid claiming:

```text
SliceTAS reduces jitter.
SliceTAS is a direct implementation of KeepON.
SliceTAS proves hardware-level deterministic transmission.
SliceTAS guarantees end-to-end TSN latency.
```

Prefer claiming:

```text
SliceTAS implements a KeepON-inspired logical calendar ring at the UPF egress.
SliceTAS creates receiver-visible temporal conformance by traffic class.
The calendarized structure survives the DPDK and NIC transmission path in this testbed.
The observed effect is not explained by module insertion or FIFO queueing alone.
```

---

## 15. Minimal replication checklist

1. Build or validate images:

```bash
upf-bess:2.4.2-dev-mlx5
upf-bess:exp-phase1
upf-bess:exp-phase2
upf-bess:slicetas
```

2. Validate SSH to TRex:

```bash
ssh -i ~/.ssh/trex_campaign_ed25519 \
  -o BatchMode=yes \
  -o IdentitiesOnly=yes \
  ubuntu@192.168.90.2 'hostname; whoami; date'
```

3. Run campaign:

```bash
nohup env \
  TREX_HOST=ubuntu@192.168.90.2 \
  TREX_TOOLKIT=/home/ubuntu/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit \
  SSH_KEY=/home/ubuntu/.ssh/trex_campaign_ed25519 \
  B0_IMAGE=upf-bess:2.4.2-dev-mlx5 \
  B1_IMAGE=upf-bess:exp-phase1 \
  B2_IMAGE=upf-bess:exp-phase2 \
  M_IMAGE=upf-bess:slicetas \
  CONDITIONS="B0 B1 B2 M" \
  REPS=10 \
  DURATION=60 \
  DT=1.0 \
  CAPTURE_LIMIT=50000 \
  COPY_RX_PCAP=0 \
  DELETE_REMOTE_PCAP=1 \
  ./experiments/slicetas_campaign/run_campaign.sh \
  > campaign_logs/b0_b1_b2_m_final_retry_$(date +%Y%m%d_%H%M%S).log 2>&1 &
```

4. Confirm completion:

```bash
LATEST=$(ls -td results/slicetas_* | head -1)

echo "running_processes=$(pgrep -af run_campaign.sh | wc -l)"
echo "summary_lines=$(wc -l < "$LATEST/summary.csv")"
echo "rx_csv_files=$(find "$LATEST" -name "rx_packets.csv" | wc -l)"
echo "pcap_files=$(find "$LATEST" -name "rx.pcap" | wc -l)"

for c in B0 B1 B2 M; do
  echo "$c $(find "$LATEST/$c" -name "rx_packets.csv" 2>/dev/null | wc -l)"
done
```

Expected:

```text
running_processes=0
summary_lines=41
rx_csv_files=40
pcap_files=0
B0 10
B1 10
B2 10
M 10
```

5. Run phase-conformance analysis.

6. Run inter-arrival analysis.

7. Report both:

- phase-aligned conformance as the primary SliceTAS result,
- inter-arrival statistics as an auxiliary description of burst/gap behavior.

---

## 16. Current final result summary

Final campaign:

```text
results/slicetas_20260602_003952
```

Operational success:

```text
running_processes=0
summary_lines=41
rx_csv_files=40
pcap_files=0
B0 10
B1 10
B2 10
M 10
```

Primary result:

```text
B0 mean conformance 23.74%
B1 mean conformance 23.74%
B2 mean conformance 23.78%
M  mean conformance 99.46%
```

Auxiliary inter-arrival result:

```text
B0, B1, and B2 remain smooth and similar.
M shows large inter-arrival variability due to gated release.
```

Technical takeaway:

```text
The calendar-ring mechanism, not simple module insertion or FIFO queueing, is responsible for the receiver-visible temporal structure.
```
