# SliceTAS — Phase Roadmap (summary)

Full conceptual positioning is in the project README you authored. This file is
the implementation phase map that the TUTORIAL references.

## Phase 1 — Passthrough reachability  (THIS PACKAGE)
- Plugin compiles, loads, inserts after FAR, attaches to worker 1 (dedicated core).
- ProcessBatch forwards immediately (passthrough_). RunTask alive, block=false.
- Validate: bessctl show module/pipeline/tc + trex_reachability.py (RX/TX > 0.90).

## Phase 2 — QFI classification
- Set passthrough_ = false (add a command or config field to toggle).
- ProcessBatch enqueues by 'qfi' into per-flow llrings (+ best-effort).
- Validate: per-queue counters == offered per flow; cross-check by inner IP.

## Phase 3 — Logical ring
- RunTask drains queues continuously, block=false, dummy_mode=logical
  (keeps the task active WITHOUT putting dummies on the wire).
- Validate: worker 1 stays busy; no reachability regression; no dummy leaks.

## Phase 4 — Physical dummy ring
- dummy_mode=physical: emit MARKED dummies when nothing eligible.
- Drop dummies at the first hop by match (reserved EtherType / blackhole IP /
  UDP port / payload marker). NEVER rely on corrupted CRC (mlx5 does FCS in HW).
- Validate: dummies visible only at first hop; report dummy overhead.

## Phase 5 — Time-aware gates
- Per-QFI windows {period, deadline, window, offset}; hyperperiod = LCM(periods).
- clock_mode=tsc for scheduling; tx_bytes_ as service counter; calibrate vs RX HW ts.
- TRex: periodic flows + TX timestamp in payload; measure per-flow at RECEIVER.
- Validate: lower deadline-miss and PDV for critical flows under bursty contention.

## Phase 6 — Comparison
- Same workload + same artificial bottleneck on:
  basic UPF (bess:pre-slicetas) | QER/MBR only | SliceTAS logical | SliceTAS physical.
- Headline: with multiple distinct deadlines, rate/priority cannot honor all;
  time-aware gating can. Receiver-side metrics are the publication metrics.

## Feasibility check (before Phase 5 experiments)
- Sum reserved windows <= hyperperiod budget at the limited egress capacity.
- Each critical queue has a window before its deadline.
- Report infeasible configs AS infeasible, not as implementation failures.
