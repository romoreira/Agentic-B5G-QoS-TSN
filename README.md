# Mobile Data Plane Reservation with Deterministic Slice Support

This README summarizes a possible research direction inspired by KeepON, but adapted to a mobile network data plane testbed with TRex, BESS UPF, PFCP, QER MBR enforcement, and optional Mellanox or commodity NICs.

The central question is whether a mobile User Plane Function, UPF, can provide stronger deterministic behavior for critical network slices by combining slice aware reservation, precise packet timing, and real control plane reconfiguration.

---

## 1. Main takeaway

Yes, this direction is feasible, but the most promising contribution is probably not a direct copy of KeepON inside the Mellanox driver.

The stronger path is to build a mobile data plane reservation mechanism around the UPF and its slice semantics, then evaluate whether deterministic or near deterministic service can be provided to critical slices under realistic GTP-U traffic contention.

A driver level contribution is possible, but it is higher risk, especially on Mellanox, because Mellanox already exposes some hardware scheduling capabilities and the driver stack is more complex. A BESS or DPDK based scheduler is more feasible in the current setup and still fits the mobile network data plane story.

---

## 2. What KeepON contributes

KeepON addresses endpoint transmission indeterminism in deterministic networks. Its key idea is to keep the NIC transmitting fixed size placeholder packets continuously, creating a predictable transmission cadence. Real packets are inserted by replacing placeholders at scheduled positions, and placeholders are dropped at the first hop.

The paper evaluates this idea with two types of experiments.

First, it uses microbenchmarks to measure endpoint timing behavior, including transmission jitter, latency, bandwidth efficiency, CPU utilization, and energy efficiency.

Second, it validates the approach in a Time Sensitive Networking, TSN, testbed where deterministic end device behavior matters for end to end schedule correctness.

The important conceptual lesson is this:

```text
A deterministic network does not only need deterministic switches.
It also needs deterministic packet release at the endpoints.
```

For mobile networks, the analogous statement is:

```text
A critical slice does not only need a configured MBR.
It also needs predictable data plane service at the UPF egress when multiple slices compete.
```

---

## 3. Why this maps naturally to the current mobile data plane setup

The current testbed already has the right ingredients for a mobile version of this idea.

```text
TRex
  generates multiple GTP-U slices

BESS UPF
  decapsulates GTP-U
  applies PDR, FAR, QER, and MBR logic
  forwards toward N6

pfcpsim and pfcpctl
  create and modify PFCP sessions
  update MBRs online

DQN and DQN-LS controller
  adapt slice MBRs using learned or latent state

Mellanox or other NICs
  provide high performance packet I/O and timestamping opportunities
```

The current system already demonstrates adaptive capacity reservation for a critical Gold slice. The next step would be to move from rate level reservation to timing aware data plane reservation.

---

## 4. Possible research contributions

### Path A, UPF centered deterministic slice scheduler

This is the most feasible path.

Implement a slice aware scheduling module inside the BESS UPF egress path. The module would classify packets by TEID, QFI, UE IP, or application filter, then place packets into slice specific queues. A calendar or time slot scheduler would reserve transmission opportunities for the critical slice.

The scheduler could provide:

```text
Gold slice reserved slots
Silver and Bronze best effort or bounded slots
Noise limited or delayed under pressure
```

This contribution would not require modifying the NIC driver. It would be a mobile data plane mechanism implemented at the UPF.

Possible name:

```text
SliceON: Deterministic Slice Reservation in Programmable Mobile User Planes
```

Why it fits your current setup:

```text
BESS is already in the path.
QER and MBR logic are already active.
PFCP modification is already working.
TRex already generates four GTP-U slices.
The current DQN-LS work already provides the control logic.
```

Scientific claim:

```text
A programmable UPF can reserve data plane service opportunities for critical slices and reduce shortage, jitter, and deadline misses under inter slice interference.
```

---

### Path B, driver assisted slice pacing at the UPF egress

This is closer to KeepON.

The idea is to add a NIC side or driver side pacing layer that creates a predictable egress cadence for critical slice packets. Instead of scheduling generic TSN flows, the driver would schedule mobile slice packets classified by TEID, QFI, or DSCP after UPF processing.

This would require deeper driver work.

Possible mechanisms:

```text
continuous egress pacing
scheduled insertion of Gold packets into reserved egress slots
best effort packets placed only in non reserved slots
optional placeholder frames to stabilize the transmit cadence
```

Risk:

```text
Many NICs generate or validate frame checksums and FCS in hardware.
It may be difficult to intentionally create placeholder frames that are dropped like KeepON does.
Mellanox drivers and firmware are complex.
Mellanox already supports some hardware scheduling features, reducing the novelty of a pure driver modification.
```

Where it could still make sense:

```text
Use a commodity NIC or Raspberry Pi style platform for the driver prototype.
Use the mobile UPF only as the workload and measurement environment.
Use Mellanox only as timestamping and receiver measurement hardware.
```

Scientific claim:

```text
A software pacing driver can provide deterministic release of mobile slice packets on commodity endpoints without relying on specialized TSN hardware.
```

---

### Path C, hybrid TSN and mobile slicing bridge

This path treats the UPF as a bridge between mobile slicing and a deterministic TSN domain.

Gold slice traffic arrives through GTP-U, is decapsulated by the UPF, mapped to a deterministic traffic class, and forwarded into a TSN scheduled domain. Silver and Bronze remain best effort or lower priority.

This is a strong systems story if you can add a TSN switch or a TSN capable direct link.

The contribution becomes:

```text
mapping mobile network slice semantics into deterministic Ethernet service classes
```

Evaluation would show whether a mobile slice can inherit deterministic behavior after UPF decapsulation.

Scientific claim:

```text
A programmable UPF can translate 5G slicing semantics into deterministic TSN style service at the data network boundary.
```

---

### Path D, latent controller plus deterministic egress scheduler

This is the most aligned with the current paper.

The DQN-LS controller already learns when Gold will need protection. Instead of only changing MBRs, the controller could also configure deterministic slice reservations.

For example:

```text
DQN-LS predicts latent pressure
PFCP modifies MBRs
BESS calendar scheduler reserves Gold egress slots
non critical slices use residual slots
```

This creates a bridge between the current latent space paper and a future deterministic data plane paper.

Scientific claim:

```text
Predictive latent control can configure deterministic data plane reservations before critical slice contention occurs.
```

---

## 5. Should this be done on Mellanox

Mellanox is useful, but not necessarily as the first driver modification target.

### Good uses of Mellanox

```text
high throughput TRex ports
hardware timestamping
PTP experiments
receiver side timing measurement
comparison against hardware assisted scheduling
high rate stress tests
```

### Risky uses of Mellanox

```text
deep driver modification
placeholder frame injection
custom FCS corruption
firmware dependent scheduling behavior
mixing DPDK PMD mode with Linux driver timing features
```

If the current Mellanox cards are bound to DPDK for TRex or BESS, the Linux kernel driver path may not even be in the packet path. In that case, modifying the Linux driver will not affect the active experiment.

Recommended role:

```text
Use Mellanox for measurement and high performance baselines.
Use BESS or DPDK for the first programmable data plane contribution.
Use commodity NICs for a KeepON like driver prototype only if the paper direction truly requires driver novelty.
```

---

## 6. What can be done with the current setup immediately

The current setup can support a strong first version without new hardware.

### Immediate experiment

```text
Critical Gold GTP-U slice
Silver and Bronze competing slices
Hidden burst pressure
Shared N6 egress bottleneck
BESS UPF enforces MBRs and optional scheduler
PFCP modifies policies online
TRex generates traffic and measures throughput
```

### Add to BESS

```text
slice classifier after GTP-U decapsulation
per slice queues
calendar or weighted slot scheduler
Gold reserved service budget
Silver and Bronze residual service
Noise capped or delayed under pressure
```

### Compare against current policies

```text
Fixed MBR
Reactive threshold
DQN
DQN-LS
DQN-LS plus deterministic egress reservation
```

This would produce a clean progression from adaptive rate control to adaptive timing aware reservation.

---

## 7. What needs a second setup

A stronger deterministic claim needs better timing instrumentation.

### Recommended second setup

```text
Talker or UPF egress host
  BESS or driver scheduler

Direct Ethernet link or TSN switch
  optional for first version

Listener host
  hardware timestamping NIC
  tcpdump or custom timestamp capture
  PTP synchronized clock if multi host timing is needed
```

### Best hardware options

```text
Intel i210 or i225
  useful hardware timestamping and LaunchTime baseline

Mellanox ConnectX
  useful high performance timestamping and hardware scheduling comparison

Commodity NIC or Raspberry Pi
  useful if the goal is a KeepON style standard NIC prototype
```

---

## 8. Benchmark design inspired by KeepON

KeepON uses a strong benchmark structure that can be adapted to mobile data plane slicing.

### Microbenchmark 1, TX timing determinism

Question:

```text
Does the scheduler reduce packet release jitter for the critical slice
```

Metrics:

```text
inter departure time jitter
inter arrival time jitter
packet delay variation
schedule deviation
p50, p90, p99, max jitter
```

Baselines:

```text
standard BESS forwarding
BESS QER MBR only
Linux ETF or TAPRIO when available
Mellanox or Intel hardware scheduling if available
proposed slice scheduler
```

### Microbenchmark 2, advance time and freshness

Question:

```text
How late can Gold packets arrive before their scheduled transmission and still meet timing
```

Metrics:

```text
minimum safe advance time
deadline miss ratio
jitter versus advance time
freshness of delivered data
```

### Microbenchmark 3, bandwidth efficiency

Question:

```text
How much capacity is wasted by deterministic reservation
```

Metrics:

```text
Gold throughput
non Gold throughput
unused reserved slots
payload efficiency
padding or placeholder overhead
```

### Microbenchmark 4, CPU and energy overhead

Question:

```text
How expensive is deterministic slice service
```

Metrics:

```text
CPU utilization
core occupancy
power if available
packets per second
BESS module processing cost
DPDK poll loop cost
```

### Microbenchmark 5, hidden burst resilience

Question:

```text
Can the critical slice keep timing when hidden pressure appears
```

Metrics:

```text
Gold shortage
Gold jitter
deadline misses
burst recovery time
non Gold goodput during burst
```

### System benchmark, mobile slicing case study

Question:

```text
Can the UPF protect a critical mobile slice while forwarding realistic competing traffic
```

Scenario:

```text
Gold periodic control traffic
Silver video or telemetry like traffic
Bronze best effort traffic
Noise hidden burst
GTP-U encapsulation on N3
UPF decapsulation and scheduling
N6 forwarding toward receiver
```

---

## 9. Fair baselines for the proposed mobile data plane work

### Baseline 0, default UPF forwarding

No special scheduling. BESS forwards after decapsulation and QER processing.

Purpose:

```text
Show the cost of no deterministic reservation
```

### Baseline 1, fixed MBR

Keep static MBRs for Gold, Silver, Bronze, and Noise.

Purpose:

```text
Show that static rate allocation does not guarantee critical service under bursts
```

### Baseline 2, reactive MBR control

Use threshold rules to reduce non critical MBRs after pressure appears.

Purpose:

```text
Show the benefit and limitation of simple online adaptation
```

### Baseline 3, hardware assisted scheduling

Use SO_TXTIME, ETF, TAPRIO, Intel LaunchTime, or Mellanox scheduling if available.

Purpose:

```text
Compare against hardware timing support
```

### Baseline 4, DQN-LS MBR only

Use the current latent controller without deterministic egress scheduling.

Purpose:

```text
Separate rate adaptation gains from timing reservation gains
```

### Proposed, DQN-LS plus deterministic slice reservation

Use latent control to configure both MBR and reserved service opportunities.

Purpose:

```text
Show the combined benefit of prediction and deterministic data plane scheduling
```

---

## 10. Evaluation metrics

### Critical slice metrics

```text
Gold shortage
Gold throughput
Gold packet delay variation
Gold inter arrival jitter
Gold deadline miss ratio
Gold protection score
```

### System metrics

```text
uplink utilization
non Gold throughput
fairness among non critical slices
scheduler overhead
PFCP modification latency
BESS processing latency
CPU usage
power usage if measurable
```

### Determinism metrics

```text
schedule error
p99 jitter
max jitter
burst induced delay spike
time to recover after burst
slot violation ratio
```

---

## 11. Minimal implementation plan

### Phase 1, measurement first

Add timing measurements to the current testbed.

Tasks:

```text
capture N6 packet timestamps
separate packets by source UE IP or UDP port
compute inter arrival jitter per slice
compute delay variation per slice
compare Fixed, Reactive, DQN, and DQN-LS
```

Outcome:

```text
A baseline timing profile of the existing mobile data plane
```

### Phase 2, BESS slice scheduler

Implement a BESS module or pipeline modification.

Tasks:

```text
classify N6 packets by slice
enqueue per slice
serve Gold according to reserved slots
serve Silver and Bronze from residual capacity
cap Noise aggressively during pressure
```

Outcome:

```text
First deterministic slice reservation prototype without NIC driver modification
```

### Phase 3, latent control integration

Let DQN-LS configure scheduler parameters.

Tasks:

```text
map actions to MBR plus reservation profile
log active reservation profile
compare against MBR only controller
```

Outcome:

```text
A full anticipatory reservation system
```

### Phase 4, optional driver prototype

Only if the paper needs driver novelty.

Tasks:

```text
choose commodity NIC or Raspberry Pi style target
prototype continuous pacing or scheduled insertion
use mobile slice packets as workload
compare with standard driver and hardware scheduling
```

Outcome:

```text
KeepON inspired endpoint support for mobile slice deterministic release
```

---

## 12. Risks and mitigations

### Risk 1, TSN guarantee is too strong a claim

Mitigation:

Use precise wording.

```text
Do not claim full TSN guarantee unless a TSN switch, clock synchronization, and schedule enforcement are actually deployed.
```

Better claim:

```text
Timing aware critical slice reservation in a mobile data plane
```

### Risk 2, driver modification is too complex

Mitigation:

Start with BESS or DPDK scheduling. Keep driver modification as optional future work.

### Risk 3, current measurement lacks hardware timestamps

Mitigation:

Use a receiver with hardware timestamping, such as Intel i210 or Mellanox, and report measurement limitations clearly.

### Risk 4, placeholders may not be feasible on Mellanox

Mitigation:

Do not rely on corrupted placeholder frames for the first version. Use explicit time slot scheduling in BESS or DPDK.

---

## 13. Recommended paper angle

A strong paper angle would be:

```text
From adaptive rate control to timing aware data plane reservation for critical mobile slices
```

Possible title:

```text
Timing Aware Data Plane Reservation for Critical Network Slicing in Programmable Mobile User Planes
```

Alternative title:

```text
Latent Space Guided Deterministic Reservation for Critical Network Slices in Mobile User Planes
```

Contributions:

```text
1. A mobile data plane reservation abstraction for critical slices.
2. A BESS based slice scheduler that reserves service opportunities after GTP-U decapsulation.
3. A latent controller that configures reservation before hidden burst pressure harms the critical slice.
4. A hardware testbed evaluation with TRex, BESS UPF, PFCP modification, and timing benchmarks inspired by KeepON.
```

---

## 14. Final recommendation

Do not start by modifying the Mellanox driver.

Start with a BESS or DPDK based timing aware slice scheduler and use the existing TRex, BESS UPF, pfcpsim, and DQN-LS infrastructure. This is the shortest path to a credible mobile network data plane contribution.

Use Mellanox for high performance traffic generation, timestamping, and hardware assisted baselines. If the results show that timing at the UPF egress is the remaining bottleneck, then a second paper or extended contribution can explore a KeepON style driver model on commodity NICs.

The best near term contribution is therefore:

```text
A programmable UPF that provides anticipatory, timing aware reservation for critical slices under inter slice interference and hidden burst pressure.
```
