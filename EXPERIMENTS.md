# EXPERIMENTS.md

## Agentic-B5G-QoS-TSN — Validated Experiment Knowledge Base

**Status:** validated working knowledge as of 2026-08-19  
**Repository:** `romoreira/Agentic-B5G-QoS-TSN`  
**Working branch:** `tas-upf-rebuild`  
**Last confirmed canonical commit during this validation sequence:** `d9dc531affc9aaa0b5a205fcc085ab18d76d81fc`

This file preserves the topology, commands, fixes, measurements, caveats, and experiment decisions that have already been validated. It is the starting point for the reviewer-driven experimental campaign.

---

# 1. Research objective

The implementation extends the OMEC/BESS UPF with a custom Time-Aware Shaper (`TasQueue`) and per-slice/QFI telemetry.

Latency validation was necessary to prove that the TAS effect is externally observable. That goal has been achieved. The next experiments must directly address the reviewer criticisms:

1. Hyperperiod sensitivity.
2. Load and saturation.
3. Scheduler comparison.
4. Scalability with increasing number of classes.
5. Runtime/reconfiguration cost.
6. Queue-size, packet-size, gate-allocation, heterogeneity, and burstiness sensitivity.
7. E2E latency, jitter, throughput, drops, queue behavior, and CPU/runtime cost as response variables.

---

# 2. Canonical FABRIC topology

There are currently two physical FABRIC nodes in the TAS experiment.

- **UE/TRex:** Atlanta FABRIC site.
- **UPF:** GPN FABRIC site.
- There is **no independent MEC node** in the current TAS validation topology.
- The UE return interface acts as the remote N6/RETURN endpoint.

Dataplane path:

```text
Atlanta / UE host
  TRex port 0
      |
      | N3 / GTP-U
      v
GPN / UPF
  OMEC/BESS
  PDR/QER/FAR
  TasQueue
      |
      | N6 / RETURN
      v
Atlanta / UE host
  TRex port 1
```

The E2E dataplane latency measured by TRex is:

```text
t_RX(port1) - t_TX(port0)
```

This is not an echo RTT, but the physical route is effectively Atlanta -> GPN -> Atlanta because traffic originates and terminates on the UE/TRex host while traversing the remote UPF.

A control-plane RTT of approximately **26 ms** was observed between Atlanta and GPN. The approximately **25.9–26.2 ms** PASSTHROUGH dataplane latency is therefore coherent with the physical inter-site path.

---

# 3. Network addressing

## UE / TRex node

```text
N3 interface:      enp7s0np0
N3 IPv4:           10.10.10.2/24
N3 MAC:            08:c0:eb:4e:b6:ba

RETURN interface:  enp8s0np0
RETURN IPv4:       10.20.20.2/24
RETURN MAC:        08:c0:eb:4e:b6:bb

CTRL interface:    enp9s0
CTRL IPv4:         10.30.30.2/24
```

## UPF node

```text
N3 interface:      enp7s0np0
N3 IPv4:           10.10.10.1/24
N3 MAC:            10:70:fd:e5:cd:f0

RETURN/N6:         enp8s0np0
RETURN IPv4:       10.20.20.1/24
RETURN MAC:        10:70:fd:e5:cd:f1

CTRL interface:    enp9s0
CTRL IPv4:         10.30.30.1/24
```

The validated UPF setup targets Ubuntu 22.04 and mlx5/ConnectX-6.

---

# 4. Canonical runtime and Docker images

The versioned repository is the source of truth. The UPF runtime is rebuilt under:

```text
.runtime/upf
```

The canonical helper is:

```bash
./prepare-upf.sh
```

Validated images:

```text
BESS:    moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
PFCP:    moreirar/upf-pfcp:2.4.4-tas-slice-metrics
pfcpsim: moreirar/pfcpsim:patched
```

Previously observed BESS digest:

```text
sha256:a049f09c6f3bf974c2cc06a542bb975a13c249307deda1755b2f346a22c5744f
```

Do not claim an image digest or Docker Hub push state without rechecking it.

---

# 5. Slice / QFI mapping

Use neutral names only:

```text
slice1
slice2
slice3
```

Do not use Gold/Silver/Bronze terminology.

All three currently use the same MBR:

```text
1,000,000 kbps
```

These are three QoS classes / PFCP sessions. Do not automatically describe them as three distinct 3GPP S-NSSAIs.

| Slice | Base ID | UL TEID | DL TEID | QFI | UE IP |
|---|---:|---:|---:|---:|---|
| slice1 | 1 | 1 | 2 | 1 | 17.0.1.1 |
| slice2 | 11 | 11 | 12 | 2 | 17.0.2.1 |
| slice3 | 21 | 21 | 22 | 3 | 17.0.3.1 |

TRex inner return UDP destination port:

```text
9000
```

---

# 6. Critical PFCP/QER fix

The OMEC session-QER heuristic uses `>=` when comparing UL MBR values.

If application QER and session QER use the same MBR, an application QER can be incorrectly selected as the session QER, preventing the intended QFI metadata from being written.

Validated fix:

```text
application MBR = session MBR - 1 kbps
```

This fix is persisted by:

```bash
./prepare-ue.sh
```

`prepare-ue.sh` rebuilds the UE/PFCP state, reapplies the QER fix, removes the initial smoke session, and recreates the three validated sessions.

---

# 7. Golden recovery after reboot

## UPF node

```bash
cd ~/Agentic-B5G-QoS-TSN
git switch tas-upf-rebuild
git pull
./prepare-upf.sh
```

Expected final state:

```text
UPF/TAS side ready.
TAS mode: enabled with QFI 1/2/3 schedule
```

Check containers:

```bash
sudo docker ps
```

Check schedule:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_schedule EmptyArg
```

Check status:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

## UE node

```bash
cd ~/Agentic-B5G-QoS-TSN
git switch tas-upf-rebuild
git pull
./prepare-ue.sh
```

Expected sessions:

```text
class 1: baseID/UL-TEID=1,  QFI=1, UE=17.0.1.1
class 2: baseID/UL-TEID=11, QFI=2, UE=17.0.2.1
class 3: baseID/UL-TEID=21, QFI=3, UE=17.0.3.1
```

---

# 8. TAS runtime control

Validated helper:

```bash
./upf/configure-tas.sh <mode>
```

Supported modes:

```text
tas
passthrough
drain
strict
```

Internal mode values:

```text
PASSTHROUGH       = 0
QUEUE_DRAIN       = 1
STRICT_PRIORITY   = 2
TAS               = 3
```

Examples:

```bash
./upf/configure-tas.sh tas
./upf/configure-tas.sh passthrough
./upf/configure-tas.sh strict
./upf/configure-tas.sh drain
```

The helper sets the mode, resets statistics, and prints the current schedule/status. In `tas` mode it also installs the validated three-class schedule.

---

# 9. Critical `docker exec -i` fix

TAS runtime configuration originally printed success while leaving the schedule unchanged because stdin from the Python heredoc was not forwarded into the container.

Broken form:

```bash
sudo docker exec bess python3 -
```

Validated form:

```bash
sudo docker exec -i bess python3 -
```

The `-i` option is required for both Python heredoc calls in `upf/configure-tas.sh`.

---

# 10. Validated default TAS schedule

```text
hyperperiod = 1,000,000 ns = 1 ms
slot        = 1,000 ns = 1 us
phase       = 0
class key   = qfi
```

## slice1 / QFI1

```text
window:    [0, 333000) ns
max_hold:  2,000,000 ns
priority:  0
queue:     4096
```

## slice2 / QFI2

```text
window:    [333000, 666000) ns
max_hold:  2,000,000 ns
priority:  1
queue:     4096
```

## slice3 / QFI3

```text
window:    [666000, 1000000) ns
max_hold:  2,000,000 ns
priority:  2
queue:     4096
```

---

# 11. TasQueue capabilities already implemented

The custom `TasQueue` supports up to 64 classes.

Implemented behavior includes:

- bounded preallocated per-class `llring` queues;
- precomputed slot-to-class calendar;
- O(1) class selection with respect to K in TAS mode after calendar construction;
- runtime schedule reconfiguration;
- runtime mode switching;
- configurable hyperperiod, slot, phase, burst, queue size, priority, and late policy;
- QFI metadata classification;
- per-class queue and hold statistics;
- process/task cycle counters.

Runtime API:

```text
set_schedule
set_mode
get_schedule
get_status
reset_stats
```

Important global counters:

```text
packets_seen
packets_enqueued
packets_released
process_calls
task_calls
process_cycles
task_cycles
max_process_cycles
max_task_cycles
```

Important per-class counters:

```text
enqueued
released
peak_occupancy
hold_ns_sum
hold_ns_max
```

---

# 12. Known TasQueue caveat

The current task implementation busy-polls while waiting for a future gate. Consequently, `task_calls` and `task_cycles` can become very large even at low offered load.

For reviewer-facing CPU/runtime results, normalize by experiment duration, processed packets, released packets, or another clearly defined unit.

Do **not** compare raw `task_calls` across runs with different durations.

Also, `max_hold` is checked when a packet is selected/dequeued. Recheck the exact late RELEASE semantics before claiming that RELEASE occurs independently outside the gate.

---

# 13. Per-slice UPF telemetry

Validated exporter metric names include:

```text
upf_slice_packets_total
upf_slice_bytes_total
upf_slice_dropped_packets_total
```

Labels include:

```text
slice
direction
ue_ip
qfi
fseid
```

For pfcpsim sessions, `ue_ip` can appear as `unknown`. This is a cosmetic exporter limitation and does not mean traffic is absent. Slice/QFI/FSEID identify the validated sessions.

A previous 100-packet-per-slice smoke showed the intended QFI mapping with no UPF-side drops.

---

# 14. TRex setup

Validated TRex version:

```text
v3.08
```

Start the TRex server on the UE node:

```bash
cd /opt/trex-core/scripts
sudo ./t-rex-64 -i --stl --no-ofed-check
```

Validated Python API path:

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive
```

Import test:

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive

PYTHONPATH="$TREX_PY" \
python3 -c 'from trex_stl_lib.api import STLClient; print("TRex Python API: OK")'
```

Expected:

```text
TRex Python API: OK
```

---

# 15. Native latency markers required after GTP-U decapsulation

Native latency initially failed after the UPF decapsulated GTP-U because the TRex latency marker was only effective on the outer packet.

For the validated mlx5 setup, the inner IPv4 packet must preserve:

```text
IPv4 ID  = 0xffff
IPv4 TOS = 0x01
```

The local TRex source confirmed:

```text
TOS_GO_TO_CPU = 0x1
```

Validation command:

```bash
grep -R -n "TOS_GO_TO_CPU" \
  /opt/trex-core/src/bp_sim.h \
  /opt/trex-core/src/flow_stat_parser.cpp
```

Validated inner IP construction:

```python
IP(
    src=cfg["inner_src"],
    dst=INNER_DST,
    id=0xFFFF,
    tos=0x01,
)
```

---

# 16. Native E2E latency mode

Reviewer-facing E2E latency is measured with:

```text
service_mode = OFF
packet_capture = OFF
```

The native TRex latency engine is the primary E2E measurement path.

The custom packet-capture/correlation method remains useful for validation/debugging but should not be the primary paper metric unless packet-level traces are specifically required.

The current local helper is:

```text
pfcpsim-trex-lab/trex_native_latency_smoke.py
```

At the time this knowledge base was created, repository code search did not find this helper or the current modified `trex_latency_probe.py` on the canonical GitHub branch. Preserve or commit them before relying on a clean clone.

---

# 17. Current native latency smoke configuration

Validated parameters:

```text
PPS   = 997
TOTAL = 5000
```

`997 pps` avoids an obvious phase lock with the 1 ms TAS hyperperiod.

The smoke helper was parameterized with:

```python
SID = int(os.environ.get("PROBE_SID", "1"))
```

Mapping:

```text
PROBE_SID=1 -> slice1 / QFI1
PROBE_SID=2 -> slice2 / QFI2
PROBE_SID=3 -> slice3 / QFI3
```

## slice1

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive

PROBE_SID=1 \
PYTHONPATH="$TREX_PY" \
python3 pfcpsim-trex-lab/trex_native_latency_smoke.py
```

## slice2

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive

PROBE_SID=2 \
PYTHONPATH="$TREX_PY" \
python3 pfcpsim-trex-lab/trex_native_latency_smoke.py
```

## slice3

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive

PROBE_SID=3 \
PYTHONPATH="$TREX_PY" \
python3 pfcpsim-trex-lab/trex_native_latency_smoke.py
```

Expected header:

```text
Native-only latency test: sliceN/QFIN
service_mode = OFF
packet_capture = OFF
```

---

# 18. Native latency validation

With `service_mode=OFF`, `packet_capture=OFF`, and only `id=0xffff`, native RX latency stayed at zero.

After adding `tos=0x01` to the inner IPv4 packet, native latency worked without capture or service mode.

A 100-packet PASSTHROUGH smoke produced approximately:

```text
TX:       100
RX:       99
avg:      25,904 us
min:      25,891 us
max:      26,174 us
jitter:   13 us
```

This demonstrated that the approximately 26 ms baseline is not caused by packet capture or service mode.

Combined with the approximately 26 ms Atlanta-GPN control-plane RTT, the absolute dataplane latency is physically coherent with the inter-site path.

---

# 19. Cross-layer TAS validation

The key relationship is:

```text
E2E TAS latency
≈
E2E baseline latency
+
TAS gate hold
```

Internal mean hold is calculated as:

```text
hold_ns_sum / released
```

## Validated slice1 paired example

PASSTHROUGH:

```text
avg E2E = 25.898 ms
```

TAS:

```text
avg E2E = 26.095 ms
```

External increment:

```text
197 us
```

Internal TAS run:

```text
hold_ns_sum = 1,094,585,994 ns
released    = 5000
```

Mean internal hold:

```text
218.917 us
```

The externally observed increase and independently measured internal hold are close enough to validate that the TAS gate delay is observable end-to-end.

---

# 20. Preliminary per-slice latency validation

These values are validation results, not final reviewer-grade statistical results.

| Slice | QFI | PASS E2E | TAS E2E | Observed increment | Internal mean hold |
|---|---:|---:|---:|---:|---:|
| slice1 | 1 | 25.898 ms | 26.095 ms | 197 us | 218.9 us |
| slice2 | 2 | 25.886 ms | 26.117 ms | 231 us | 214.3 us |
| slice3 | 3 | 25.888 ms | 26.017 ms | 129 us | 213.5 us |

The slice3 PASS/TAS values follow the reported test sequence and should be mode-logged explicitly before reuse as formal paper data.

The most important structural result is the consistency of internal hold across the three equal-width gate windows:

```text
slice1 ≈ 218.9 us
slice2 ≈ 214.3 us
slice3 ≈ 213.5 us
```

Observed maximum holds were approximately:

```text
slice1 ≈ 667 us
slice2 ≈ 667 us
slice3 ≈ 670 us
```

---

# 21. Do not confuse E2E latency and internal hold

External E2E latency:

```text
TRex TX port0 -> remote UPF -> TRex RX port1
```

Internal scheduler hold:

```text
time waiting inside TasQueue
```

`hold_ns_sum` and `hold_ns_max` explain the TAS contribution but are not full E2E latency.

---

# 22. RX counter caveat

Some 5000-packet native runs reported `flow_stats.rx_pkts` between 4990 and 5000 while:

```text
dropped = 0
ooo     = 0
dup     = 0
```

and the TAS reported:

```text
5000 enqueued
5000 released
```

Do not call `499x/5000` real network loss without a dedicated loss-validation experiment. Loss/drop behavior belongs in the load/saturation campaign.

---

# 23. Previous hyperperiod observations

These internal TAS results were collected before the final native E2E path was validated. They remain useful as prior observations but should be rerun in the formal hyperperiod campaign.

## 1 ms hyperperiod

All 300 packets released; no TAS drops.

Average hold:

```text
slice1: 244.699 us
slice2: 225.793 us
slice3: 195.648 us
```

Maximum hold:

```text
slice1: 660.495 us
slice2: 660.065 us
slice3: 665.600 us
```

## 500 us hyperperiod

All 300 packets released.

Average hold:

```text
slice1: 105.870 us
slice2: 130.168 us
slice3:  96.527 us
```

A 200 us hyperperiod was identified as a useful next candidate.

---

# 24. Reviewer-driven experimental campaign

## Experiment A — Hyperperiod sensitivity

This is the next recommended experiment.

Suggested starting points:

```text
200 us
500 us
1 ms
```

Collect per slice:

```text
native E2E latency
jitter
TAS mean hold
TAS max hold
throughput
drops
queue occupancy
process cycles
task cycles
```

---

## Experiment B — Load / saturation

Increase offered load progressively.

Goals:

- identify when queue occupancy becomes non-trivial;
- identify when drops begin;
- quantify latency inflation near saturation;
- quantify burst accumulation around gate openings;
- compare slices under controlled load.

Collect:

```text
offered pps / Mbps
delivered throughput
drops
queue occupancy
E2E latency
jitter
hold
burstiness
CPU/cycles
```

---

## Experiment C — Scheduler comparison

Compare at least:

```text
PASSTHROUGH
STRICT_PRIORITY
TAS
```

`QUEUE_DRAIN` is an implementation/debug mode and should only become a scientific baseline if there is a clear methodological reason.

A state-of-the-art or formally justified scheduler baseline may still be necessary depending on the final reviewer response.

Use the same traffic, packet size, topology, offered load, and run duration for all schedulers.

---

## Experiment D — Scalability with K classes

TasQueue supports up to 64 classes.

Suggested K values:

```text
1
2
4
8
16
32
64
```

Measure:

```text
process_cycles / packet
task_cycles / released packet
runtime CPU
throughput
latency
jitter
drop rate
queue/memory implications
reconfiguration cost
```

Because TAS uses a precomputed slot-to-class calendar, the runtime class-selection path is intended to avoid an O(K) class scan per packet.

This experiment directly addresses reviewer concerns about complexity and scalability.

---

## Experiment E — Runtime reconfiguration

Measure schedule update behavior.

Questions:

- how long does `set_schedule` take?
- does reconfiguration interrupt forwarding?
- what happens with queued backlog?
- when does the implementation return `EBUSY`?
- how does reconfiguration cost scale with K?

Do not hide `EBUSY`; it is a relevant runtime property.

---

## Additional sensitivity experiments

Reviewer-facing coverage should also consider:

```text
queue size
packet size
gate allocation
traffic heterogeneity
burstiness
number of active classes
aggregate load
per-class load
```

Prioritize according to reviewer emphasis and available experimental time.

---

# 25. Recommended response variables

## External

```text
E2E mean latency
jitter
p50 / p95 / p99 where available
throughput
received packets
loss/drop rate
```

## Internal TasQueue

```text
packets_seen
packets_enqueued
packets_released
per-class enqueued
per-class released
peak occupancy
hold_ns_sum
hold_ns_max
process_calls
task_calls
process_cycles
task_cycles
max_process_cycles
max_task_cycles
```

## Configuration metadata

```text
mode
hyperperiod
slot
gate windows
queue size
K
packet size
offered load
slice/QFI
run ID
timestamp
```

---

# 26. Useful status commands

## Schedule — UPF node

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_schedule EmptyArg
```

## Status — UPF node

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

## Reset statistics — UPF node

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue reset_stats EmptyArg
```

Do not run BESS container commands on the UE node. `No such container: bess` simply means the command was executed on the wrong host.

---

# 27. Slice control commands

Preferred clean rebuild:

```bash
cd ~/Agentic-B5G-QoS-TSN
./prepare-ue.sh
```

Lower-level controls:

```bash
./pfcpsim-trex-lab/stop-slices.sh all
./pfcpsim-trex-lab/start-slices.sh all
```

Prefer `prepare-ue.sh` after recovery because it reapplies the QER fix.

---

# 28. Custom capture validation history

Before native latency was reliable after GTP-U decapsulation, a custom packet correlation path was used.

Payload concept:

```text
MAGIC | slice_id | qfi | reserved | seq
```

TX side:

```text
TRex port 0
UDP dst 2152
```

RX side:

```text
TRex port 1
UDP dst 9000
```

After preserving the latency markers in the inner IPv4 packet, custom capture and native TRex latency agreed closely. The custom path remains useful as a validation/debug tool.

---

# 29. Interpretation of the ~26 ms baseline

Do not subtract ~26 ms as if it were an instrumentation constant.

The baseline is physically plausible because:

- TRex is in Atlanta;
- UPF is in GPN;
- traffic goes Atlanta -> GPN -> Atlanta;
- control-plane RTT is approximately 26 ms;
- PASSTHROUGH dataplane latency is approximately 25.9 ms.

Conceptually:

```text
E2E dataplane latency
=
inter-site path
+
UPF dataplane processing
+
TAS scheduling delay
+
other small runtime effects
```

The TAS contribution is in the hundreds-of-microseconds range, much smaller than the geographic baseline.

---

# 30. Claims currently safe to make

1. Three QFI-based traffic classes traverse the UPF correctly.
2. The validated schedule contains three approximately equal TAS windows.
3. TasQueue released all 5000 packets in the observed low-load validation runs.
4. Native TRex E2E latency works after GTP-U decapsulation when the inner IPv4 packet preserves `id=0xffff` and `tos=0x01`.
5. Native latency works with service mode off and packet capture off.
6. PASSTHROUGH E2E latency is approximately 26 ms in the Atlanta-GPN-Atlanta topology.
7. TAS introduces an externally visible latency increment on the order of hundreds of microseconds.
8. Internal TAS hold is also on the order of approximately 0.2 ms.
9. Per-class maximum hold in the current 1 ms schedule is approximately 0.67 ms.
10. The next priority is reviewer-driven sensitivity/scalability experimentation, not more manual latency validation.

---

# 31. Claims NOT yet safe to make

Do not claim without additional experiments:

- that `499x/5000` native RX counts represent real network loss;
- that one slice is inherently faster than another based on one PASS/TAS pair;
- that internal `hold_ns` is E2E latency;
- that the three PFCP sessions are three distinct S-NSSAIs;
- that raw `task_calls` directly measure CPU efficiency;
- that the scheduler is optimal;
- that the current baselines are sufficient state-of-the-art comparisons;
- that K=64 scalability has already been experimentally demonstrated;
- that reconfiguration cost has already been characterized;
- that the preliminary per-slice latency table is final paper statistics.

---

# 32. Recommended next action

Proceed with **Experiment A — Hyperperiod sensitivity** using the now-validated native E2E measurement path.

Do not spend additional time manually repeating PASS/TAS per-slice latency pairs unless a specific anomaly must be debugged.

For each hyperperiod:

1. configure the exact schedule;
2. run the relevant slices;
3. record native E2E latency and jitter;
4. record TAS internal hold and queue statistics;
5. record throughput and drops;
6. record normalized cycle/runtime metrics;
7. save the exact configuration with the results.

Then proceed to:

```text
load/saturation
scheduler comparison
K scalability
runtime reconfiguration
additional sensitivities
```

---

# 33. Pre-experiment checklist

```text
[ ] Correct branch: tas-upf-rebuild
[ ] UPF recovered with prepare-upf.sh
[ ] UE sessions recovered with prepare-ue.sh
[ ] BESS container running
[ ] QFI1/QFI2/QFI3 session mapping confirmed
[ ] TRex server running
[ ] TRex Python API imports correctly
[ ] TAS mode/configuration explicitly logged
[ ] TAS statistics reset before run
[ ] service_mode OFF for native E2E latency
[ ] packet capture OFF for native E2E latency
[ ] inner IPv4 uses id=0xffff and tos=0x01
[ ] PPS, packet count, packet size, hyperperiod, and gate windows logged
[ ] run output saved
[ ] TasQueue get_status saved after the run
```

---

# 34. Repository-state notes

Validated repository-side files include:

```text
prepare-upf.sh
prepare-ue.sh
upf/setup-upf.sh
upf/configure-tas.sh
pfcpsim-trex-lab/slices.env
```

At the time this document was generated, repository code search did not find the local final-latency helpers:

```text
pfcpsim-trex-lab/trex_native_latency_smoke.py
pfcpsim-trex-lab/trex_latency_probe.py
```

Before depending on a clean clone for the next campaign, commit or explicitly preserve/recreate these helpers.

This is currently the most important reproducibility gap in the otherwise canonical recovery process.

---

# 35. Branch safety

The TAS work is isolated in:

```text
tas-upf-rebuild
```

The main branch was intentionally left untouched during the rebuild/validation sequence.

Before committing experiment automation:

```bash
git branch --show-current
git rev-parse HEAD
git status --short
```

Expected branch:

```text
tas-upf-rebuild
```

---

# 36. Working mental model

```text
PFCP sessions
   |
   +-- slice1 / QFI1
   +-- slice2 / QFI2
   +-- slice3 / QFI3
            |
            v
       OMEC/BESS UPF
            |
            v
         TasQueue
            |
            +-- PASSTHROUGH
            +-- QUEUE_DRAIN
            +-- STRICT_PRIORITY
            +-- TAS
                    |
                    v
        per-class gate schedule
                    |
                    v
         RETURN link to Atlanta
                    |
                    v
          TRex native RX latency
```

External E2E latency answers:

```text
What did the sender-to-receiver dataplane experience?
```

Internal TasQueue telemetry answers:

```text
What did the scheduler itself contribute?
```

Reviewer-driven experiments should use both.

---

# 37. Short command reference

## UPF recovery

```bash
cd ~/Agentic-B5G-QoS-TSN
./prepare-upf.sh
```

## UE recovery

```bash
cd ~/Agentic-B5G-QoS-TSN
./prepare-ue.sh
```

## TAS

```bash
./upf/configure-tas.sh tas
```

## PASSTHROUGH

```bash
./upf/configure-tas.sh passthrough
```

## STRICT PRIORITY

```bash
./upf/configure-tas.sh strict
```

## TAS status

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

## TAS schedule

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_schedule EmptyArg
```

## TRex server

```bash
cd /opt/trex-core/scripts
sudo ./t-rex-64 -i --stl --no-ofed-check
```

## slice1 native latency

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive
PROBE_SID=1 PYTHONPATH="$TREX_PY" \
python3 pfcpsim-trex-lab/trex_native_latency_smoke.py
```

## slice2 native latency

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive
PROBE_SID=2 PYTHONPATH="$TREX_PY" \
python3 pfcpsim-trex-lab/trex_native_latency_smoke.py
```

## slice3 native latency

```bash
TREX_PY=/opt/trex-core/scripts/automation/trex_control_plane/interactive
PROBE_SID=3 PYTHONPATH="$TREX_PY" \
python3 pfcpsim-trex-lab/trex_native_latency_smoke.py
```

---

**End of validated knowledge base.**

