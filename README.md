# SliceTAS

## KeepON inspired time aware UPF egress shaping for mobile slices

SliceTAS is a proposed BESS UPF plugin that brings the main architectural insight of KeepON into a mobile network dataplane setting. The goal is not to reproduce KeepON at the NIC driver level. The goal is to build a UPF level time aware egress shaper that can protect QoS flows or slices with different timing promises under shared bottleneck contention.

The central idea is simple. A dedicated BESS worker keeps an always active egress task running. At each scheduling step, the task emits either a packet from a critical QFI queue, a best effort packet, or a dummy packet. This creates a controlled service rhythm at the UPF egress. The rhythm is then used to enforce gate windows for slices with different deadlines.

This README records the concept, scope, implementation roadmap, validation plan, and experimental baselines.

## Conceptual positioning

SliceTAS should be presented as time aware UPF egress shaping, not as a complete TSN implementation.

KeepON operates at the NIC driver and DMA ring level. It continuously transmits placeholder frames and replaces placeholders with real packets at scheduled slots. Because it controls the driver path near the hardware, the placeholder stream becomes a physical timing reference.

SliceTAS operates inside BESS, before the NIC. It does not directly control the real NIC DMA ring, the NIC hardware queue, or the final physical transmission instant. Therefore, its timing reference must be described carefully.

The defensible claim is this.

SliceTAS adapts the KeepON placeholder and ring idea to the UPF egress dataplane. It uses a dedicated BESS task, QFI based queues, and time aware gate windows to regulate when each slice is allowed to leave the UPF under contention.

The claim to avoid is this.

SliceTAS provides the same nanosecond level deterministic transmission as KeepON.

The expected contribution is not NIC level deterministic transmission. The expected contribution is mobile slice aware temporal service at the UPF egress.

## Core hypothesis

Rate limiting and priority alone are not enough to satisfy multiple slice deadlines when several QoS flows share the same UPF egress bottleneck.

A UPF egress shaper that combines QFI aware queues, a dedicated always active task, and time aware gate windows can reduce deadline misses and packet delay variation for critical slices under bursty contention.

## What SliceTAS is

1. A BESS plugin deployed out of tree.
2. A UPF egress module inserted after FAR forwarding and before the N6 output port.
3. A QFI aware shaper that maps QoS flows to timing windows.
4. A dedicated worker task that never blocks during the experiment.
5. A KeepON inspired ring abstraction at the BESS scheduler level.
6. A mechanism to compare time aware UPF egress shaping against a basic BESS UPF pipeline.

## What SliceTAS is not

1. It is not a full IEEE 802.1Qbv implementation.
2. It is not a replacement for a TSN capable NIC.
3. It is not a PTP synchronized hardware scheduler.
4. It does not directly control the NIC DMA ring.
5. It should not be advertised as providing KeepON level nanosecond precision.
6. It does not make the UPF deterministic by itself unless the egress bottleneck, worker placement, and measurement setup are controlled.

## Relationship to KeepON

KeepON provides the design inspiration.

1. KeepON keeps the endpoint transmitter active with placeholder packets.
2. KeepON uses the stream of fixed size placeholders as a timing reference.
3. KeepON replaces placeholders with real packets at scheduled slots.
4. KeepON isolates traffic by assigning parts of the transmission structure to traffic classes.
5. KeepON evaluates the method against a standard driver and a hardware offload baseline.

SliceTAS adapts these ideas as follows.

1. The BESS worker replaces the NIC driver polling loop.
2. The BESS task replaces the driver level continuous pacing mechanism.
3. Per QFI queues replace application level real time queues.
4. Gate windows per QFI replace driver level slot ownership.
5. Dummy packets keep the task rhythm active during idle periods.
6. Receiver side per flow timestamping validates whether the UPF egress service actually improves deadline behavior.

The key conceptual difference is the control point.

KeepON controls endpoint transmission near the NIC. SliceTAS controls packet service before the NIC in the UPF dataplane.

## Naming recommendation

Use one of these names in the paper and artifact.

1. SliceTAS, Time Aware UPF Egress Shaper.
2. SliceTAS, KeepON inspired UPF egress shaping.
3. Time Aware UPF Dataplane for Slice Deadline Protection.

Avoid titles that imply full TSN compliance unless the implementation later includes strict TSN components such as PTP aligned schedules, IEEE 802.1Qbv compatible gate control, and hardware timestamp validated transmission windows.

## Architecture

SliceTAS is implemented as a BESS plugin.

```text
bess/plugins/slice_tas/
  modules/
    slice_tas.h
    slice_tas.cc
  protobuf/
    slice_tas_msg.proto
  bessctl_conf/
    slice_tas.bess
```

The plugin combines three behaviors.

1. Queue behavior.

   The `ProcessBatch` path receives packets from the UPF pipeline and enqueues them according to QFI. Critical QFIs receive dedicated queues. Other packets are placed in a best effort queue.

2. Source behavior.

   The `RunTask` path is always active. It emits packets according to the current gate window. If no eligible real packet exists, it emits either a best effort packet or a dummy packet depending on the selected dummy mode.

3. Gate behavior.

   A Gate Control List defines when each critical QFI may be served. Each flow has a period, deadline, window, and offset within the hyperperiod.

## UPF integration point

The intended insertion point is the uplink egress path after FAR forwarding and before the N6 output port.

Conceptual pipeline.

```text
executeFAR:farForwardUAction
  -> sliceTAS::SliceTAS(...)
  -> ports[parser.core_ifname].rtr
```

The plugin should be attached to a dedicated worker.

```text
sliceTAS.attach_task(wid=1)
```

The expected worker layout is this.

1. Worker 0 runs the original BESS UPF leaves.
2. Worker 1 runs only SliceTAS.
3. The VM pins worker 1 to an isolated CPU core.
4. The host configuration uses CPU isolation when possible, such as `isolcpus`, `nohz_full`, and `rcu_nocbs`.

## Timing model

The first prototype should not rely exclusively on `tx_bytes_` as a physical clock.

Inside BESS, counting transmitted bytes is initially a logical service counter. It does not automatically represent the exact physical departure time at the NIC because packets still pass through DPDK burst transmission, the NIC TX queue, and the hardware datapath.

Recommended timing model for version 1.

1. Use `rte_get_tsc_cycles()` or an equivalent high resolution DPDK time source as the main scheduling clock.
2. Use `tx_bytes_` as a service counter to track how much egress budget SliceTAS has emitted.
3. Calibrate the logical service behavior with receiver side hardware timestamps on N6.
4. Report the difference between intended gate time and observed departure time as a metric.

Recommended timing model for version 2.

1. Keep the TSC clock as the scheduling reference.
2. Maintain `tx_bytes_` as a byte service clock.
3. Compare TSC based scheduling and byte clock scheduling under fixed packet sizes.
4. Use the receiver timestamp trace to estimate how stable the UPF egress service rhythm is.
5. Report whether the byte clock can be used as a practical approximation of a physical service clock in this setup.

This language is safer than saying that SliceTAS has an EPHC equivalent. It has a logical service clock inspired by KeepON, but it is not a NIC hardware clock.

## Dummy modes

SliceTAS should support two dummy modes because each mode answers a different research question.

### Mode A, logical ring

The module keeps the worker active but does not necessarily send dummy packets to the physical N6 link.

Use this mode for early debugging.

Expected value.

1. Lower risk.
2. Easier reachability tests.
3. No artificial dummy load on the physical link.
4. Good for validating queueing, QFI classification, gate logic, and worker placement.

Limitation.

This mode is less close to KeepON because it does not maintain a physical placeholder stream on the egress link.

### Mode B, physical ring

The module emits dummy packets when no real packet is eligible. The first hop receiver or sink drops dummies by matching a reserved EtherType, destination IP, UDP port, or payload marker.

Use this mode for the KeepON inspired experiment.

Expected value.

1. Closer to the placeholder stream idea.
2. Maintains continuous pressure on the egress path.
3. Allows evaluation of whether a continuous service rhythm improves timing behavior under contention.

Limitation.

Dummy packets consume physical bandwidth until the first hop. Therefore, dummy traffic must be included in the egress budget and reported as overhead.

Important implementation note.

Do not rely on corrupted CRC dummies in this setup. With Mellanox and DPDK, the final FCS is handled by hardware, so a CRC based drop mechanism is not a safe assumption. Use an explicit dummy marker and drop by match at the first hop.

## Plugin interface

The protobuf configuration should include the flow timing configuration, dummy behavior, queue size, and timing mode.

```text
message SliceTASArg {
  message Flow {
    uint32 qfi = 1;
    uint64 period_ns = 2;
    uint64 deadline_ns = 3;
    uint64 window_ns = 4;
    uint64 offset_ns = 5;
  }

  repeated Flow flows = 1;
  uint64 hyperperiod_ns = 2;
  uint64 slot_ns = 3;
  uint32 queue_size = 4;
  bytes dummy_template = 5;
  string dummy_mode = 6;
  string clock_mode = 7;
}
```

Suggested values.

```text
dummy_mode = logical | physical
clock_mode = tsc | byte_service | hybrid
```

The first implementation should start with `clock_mode = tsc` and `dummy_mode = logical`.

## Core module logic

`Init` should do the following.

1. Read the flow configuration.
2. Register or locate the `qfi` metadata attribute.
3. Allocate one queue per critical QFI.
4. Allocate one best effort queue.
5. Build the gate schedule.
6. Prepare the dummy packet template.
7. Initialize stats counters.

`ProcessBatch` should do the following.

1. Read the packet QFI metadata.
2. Map the QFI to a critical queue or the best effort queue.
3. Enqueue the packet.
4. Drop and count the packet if the queue is full.
5. Never perform gate decisions on this path.

`RunTask` should do the following.

1. Read the current scheduling time.
2. Determine the active gate window within the hyperperiod.
3. Try to dequeue one or more packets from the eligible critical queue.
4. If the critical queue is empty and best effort is allowed, dequeue best effort traffic.
5. If no real packet can be emitted, emit a dummy packet or no physical packet depending on dummy mode.
6. Forward the selected batch to the next module.
7. Update service counters.
8. Return `block=false` during active experimental runs.

## Burst handling

BESS and DPDK generally perform better with bursts. However, uncontrolled bursts can destroy the intended temporal cadence.

Use bounded bursts.

1. Define a maximum burst size.
2. Define a gate budget in bytes or packets.
3. Do not emit more than the active window allows.
4. Record the intended gate time for each emitted packet when possible.
5. Validate the observed inter departure behavior at the receiver.

Start with burst size 1 for correctness. Increase only after the gate logic is validated.

## Build plan

### Local module validation

```bash
git clone https://github.com/omec-project/bess.git
cd bess
mkdir -p plugins/slice_tas
# copy the plugin files into plugins/slice_tas
./build.py --plugin plugins/slice_tas
./bessctl/bessctl run plugins/slice_tas/bessctl_conf/slice_tas
```

### UPF image build

```bash
git clone https://github.com/omec-project/upf.git
cd upf
git clone https://github.com/omec-project/bess.git
mkdir -p bess/plugins
cp -r <slice_tas> bess/plugins/slice_tas
DOCKER_TARGETS=bess make docker-build
```

The important rule is this.

The plugin must be present when the BESS build image is created. If the BESS daemon is built before the plugin is copied into `bess/plugins`, the final UPF container will not contain the SliceTAS module.

## Incremental validation plan

Do not start with the full scheduler. Validate one property at a time.

### Stage 1, passthrough reachability

Goal.

Confirm that the plugin can be inserted into the UPF pipeline without breaking traffic.

Implementation.

1. Compile SliceTAS.
2. Insert SliceTAS after FAR forwarding.
3. Attach SliceTAS to worker 1.
4. Run one GTP U flow from TRex.
5. Keep the module in passthrough mode.

Pass condition.

1. Receiver sees the decapsulated traffic.
2. Throughput matches the baseline.
3. No unexpected drops occur.
4. `bessctl show tc` shows SliceTAS alone on worker 1.

### Stage 2, QFI classification

Goal.

Confirm that packets are mapped to the correct internal queues.

Implementation.

1. Enable QFI based enqueueing.
2. Keep scheduling disabled.
3. Generate four flows with distinct QFIs.
4. Count packets per queue.

Pass condition.

1. Queue counters match the offered flows.
2. Receiver side flow counters match the expected inner IPs.
3. No QFI is misclassified as best effort unless intentionally configured.

### Stage 3, logical ring

Goal.

Validate the always active task without physical dummy overhead.

Implementation.

1. Enable `RunTask` with `block=false`.
2. Enable logical dummy mode.
3. Keep gates simple.
4. Emit real packets when available.

Pass condition.

1. Worker 1 stays active.
2. No reachability regression occurs.
3. The module reports stable service loop statistics.
4. No dummy packet leaks to the receiver in logical mode.

### Stage 4, physical dummy mode

Goal.

Evaluate the KeepON inspired placeholder behavior.

Implementation.

1. Enable physical dummy mode.
2. Mark dummies with a reserved pattern.
3. Drop dummies at the first hop receiver.
4. Measure total egress load, real traffic load, and dummy overhead.

Pass condition.

1. Dummies are visible only at the first hop.
2. Dummies do not contaminate application flow measurements.
3. The egress service rhythm becomes more stable than in idle or burst only operation.
4. Dummy overhead is reported explicitly.

### Stage 5, time aware gates

Goal.

Validate deadline aware service by QFI.

Implementation.

1. Configure critical QFIs with different periods, offsets, windows, and deadlines.
2. Generate periodic traffic with timestamps in the payload.
3. Limit the N6 egress capacity to create a controlled bottleneck.
4. Measure per flow latency and deadline misses at the receiver.

Pass condition.

1. Critical flows have lower deadline miss ratio than in the baseline.
2. Critical flows show lower packet delay variation.
3. Best effort traffic absorbs most degradation.
4. The configured deadlines are not violated under feasible offered load.

### Stage 6, final comparison

Goal.

Compare SliceTAS against the basic BESS UPF pipeline under the same mobile slice workload.

Pipelines.

1. Basic UPF, original BESS UPF without SliceTAS.
2. Rate limited UPF, QER or per slice MBR only.
3. Priority UPF, if available in the pipeline.
4. SliceTAS logical ring.
5. SliceTAS physical ring.

The most important comparison is basic UPF versus SliceTAS under the same offered load and the same bottleneck.

## Traffic design

Use three or four slices.

1. Gold, critical and low deadline.
2. Silver, intermediate deadline.
3. Bronze, relaxed deadline.
4. Best effort or hidden burst traffic.

Generate traffic with the following properties.

1. Periodic packets for critical slices.
2. Distinct QFI values.
3. Distinct inner IP addresses.
4. Timestamp in payload.
5. Optional sequence number in payload.
6. Burst or sinusoidal competing traffic to create contention.

The egress must be artificially limited. Do not evaluate only at 25 Gbps if the bottleneck never appears.

## Measurement plan

Measure at the receiver, not only inside BESS.

Packet identification.

1. Inner IP address.
2. QFI when available.
3. Payload sequence number.
4. Payload timestamp.

Timing source.

1. Receiver hardware timestamp when available.
2. PHC based timestamping on the TRex host if the NIC supports it.
3. Software timestamp only for early debugging.

Primary metrics.

1. Deadline miss ratio per flow.
2. Packet delay variation per flow.
3. Inter arrival jitter per flow.
4. P99 and P999 latency per flow.
5. Gate violation ratio.
6. Slot adherence error.
7. Egress service rhythm error.
8. Throughput per slice.
9. Drop ratio per slice.
10. Dummy overhead ratio.
11. Worker 1 CPU utilization.
12. Best effort degradation under critical slice protection.

The receiver side metrics are the publication metrics. The internal BESS counters are diagnostic metrics.

## Baselines

Use at least these baselines.

### Baseline 0, basic UPF

Original BESS UPF pipeline without SliceTAS.

Purpose.

Show what happens when the UPF forwards according to the default pipeline under a shared bottleneck.

### Baseline 1, fixed MBR or QER only

Use fixed maximum bit rate limits per slice.

Purpose.

Show that rate control alone does not guarantee deadlines when timing windows matter.

### Baseline 2, priority only

Use priority mapping if available.

Purpose.

Show that priority can protect one class but does not provide explicit multi deadline temporal service.

### Baseline 3, oracle schedule

Use an offline schedule generated from the known traffic pattern.

Purpose.

Provide an upper bound for feasible timing behavior. The oracle is not a deployable baseline, but it helps separate implementation limitations from infeasible workloads.

### Proposed system

SliceTAS with time aware gates.

Compare two variants.

1. Logical ring.
2. Physical ring.

## Feasibility checks

Before running the final experiments, check whether the workload is feasible.

1. Sum the reserved windows within the hyperperiod.
2. Confirm that the sum does not exceed the configured egress capacity.
3. Confirm that each critical queue has a window before its deadline.
4. Confirm that the burst load does not intentionally exceed the protected capacity unless the experiment is designed to test overload.
5. Report infeasible configurations as infeasible, not as implementation failures.

## Expected plots

1. Deadline miss ratio by slice.
2. P99 latency by slice.
3. Packet delay variation by slice.
4. Inter arrival jitter over time.
5. Throughput by slice under burst contention.
6. Dummy overhead over time.
7. Gate adherence error over time.
8. Timeline showing gate windows and observed packet departures.
9. Worker CPU utilization.
10. Basic UPF versus QER only versus SliceTAS.

## Expected paper claim

A strong and defensible claim is this.

SliceTAS shows that timing aware service at the UPF egress can protect mobile slices with different deadlines more effectively than basic forwarding or fixed rate limits under shared bottleneck contention.

A stronger claim that requires more evidence is this.

A KeepON inspired placeholder service rhythm can stabilize egress timing in a software UPF, even without NIC level scheduled transmission support.

A claim to avoid is this.

SliceTAS provides TSN equivalent deterministic transmission on commodity NICs.

## Risks and mitigation

### Risk 1, the BESS clock is not the physical NIC clock

Mitigation.

Use TSC for scheduling, `tx_bytes_` for service accounting, and receiver hardware timestamps for validation.

### Risk 2, dummy traffic consumes bandwidth

Mitigation.

Separate logical dummy and physical dummy modes. Report dummy overhead explicitly.

### Risk 3, worker interference breaks cadence

Mitigation.

Attach SliceTAS to a dedicated worker. Pin the worker to an isolated CPU. Verify with `bessctl show tc` and host CPU tools.

### Risk 4, bursts hide the scheduling effect

Mitigation.

Start with periodic traffic. Add burst traffic only after the baseline periodic workload is validated.

### Risk 5, the GCL is infeasible

Mitigation.

Add a feasibility checker before experiments. Report infeasible loads as such.

### Risk 6, results look like rate limiting only

Mitigation.

Include a QER or fixed MBR baseline. Show that SliceTAS improves deadline and jitter metrics beyond throughput allocation.

### Risk 7, hardware timestamping is unavailable or unstable

Mitigation.

Use software timestamping only for early debugging. Do not use it as the final evidence for deterministic behavior.

## Artifact checklist

1. `slice_tas.h` created.
2. `slice_tas.cc` created.
3. `slice_tas_msg.proto` created.
4. Local BESS plugin build passes.
5. Isolated BESS module test passes.
6. UPF image builds with plugin included.
7. UPF pipeline starts with SliceTAS inserted.
8. Worker 1 runs only SliceTAS.
9. Passthrough reachability passes.
10. QFI classification passes.
11. Logical ring passes.
12. Physical dummy drop passes.
13. Gate schedule passes under simple workload.
14. Multi slice workload passes.
15. Baseline comparison scripts run.
16. Receiver side metrics are exported as CSV.
17. Plot scripts generate publication figures.

## Minimal experimental CSV outputs

At minimum, produce these files.

```text
results/rx_packets.csv
results/flow_metrics.csv
results/gate_metrics.csv
results/slicetas_stats.csv
results/worker_cpu.csv
results/experiment_config.json
```

`rx_packets.csv` should include these fields.

```text
time_rx_ns
flow_id
inner_src_ip
inner_dst_ip
qfi
seq
payload_tx_time_ns
latency_ns
is_dummy
```

`flow_metrics.csv` should include these fields.

```text
experiment
pipeline
flow_id
slice
qfi
period_ns
deadline_ns
throughput_mbps
drop_ratio
deadline_miss_ratio
latency_p50_ns
latency_p99_ns
latency_p999_ns
pdv_ns
jitter_ns
```

`gate_metrics.csv` should include these fields.

```text
experiment
pipeline
flow_id
qfi
expected_gate_ns
observed_departure_ns
gate_error_ns
gate_violation
```

`slicetas_stats.csv` should include these fields.

```text
time_ns
qfi
queue_depth
packets_enqueued
packets_dequeued
packets_dropped
dummies_emitted
be_packets_emitted
critical_packets_emitted
```

## Next implementation order

1. Implement the plugin skeleton and passthrough mode.
2. Build BESS locally with the plugin.
3. Add SliceTAS to the UPF pipeline with workers set to 2.
4. Run one flow from TRex and validate reachability.
5. Add QFI classification and counters.
6. Add the logical ring.
7. Add simple gate windows.
8. Add payload timestamps to the TRex generator.
9. Build the receiver side measurement script.
10. Add physical dummy mode.
11. Run basic UPF, QER only, and SliceTAS comparisons.
12. Generate the final CSV files and plots.

## One sentence summary

SliceTAS is a KeepON inspired but UPF scoped mechanism that uses a dedicated BESS egress task, QFI aware queues, and time aware gate windows to evaluate whether temporal service at the mobile core dataplane can protect slices with different deadlines under shared bottleneck contention.
