# 🎯 Campaign B: synchronized receiver timing

Both VMs at one FABRIC site, `CLOCK_REALTIME` disciplined by PTP, cycle origin = PTP time mod T,
receiver windows fixed in advance (θ = 0). Every probe is joined from TRex TX, through the
TasQueue trace, to the RETURN NIC hardware timestamp.

| Directory | Content |
|---|---|
| [`revision/`](revision/) | `run_campaign.sh` (unattended runner), `campaign.json` (matrix), `workload.py`, `upf_ctl.py`, `analyze_revision.py`, `revision_figures.py`, tests |
| [`probe_trace/`](probe_trace/) | probe ID, TasQueue trace decoding and per-probe join |
| [`reproduce.sh`](reproduce.sh) | all tables and figures from archived or new runs |

| Block | Question | Modes |
|---|---|---|
| B1 | Do packets arrive in their windows? | passthrough, drain, strict, TAS |
| B6 | Same, unmodified UPF | stock |
| B2 | 18 operating points: T, frame size, load, queue, traffic model, K | 4 modes |
| B3 | Critical class under congestion; where are packets lost? | 4 modes + stock |
| B4 | Per-worker capacity, 100 Gb/s meter | 4 modes |
| B7, B7b | Best-effort throughput with a non-work-conserving calendar | passthrough, TAS |
| emulation | Phase-locked source with uplink PDV, on measured B1 distributions | passthrough, TAS |

The traffic generator cannot place packets at sub-millisecond phases, so the phase-locked case is
emulated from the measured per-packet distributions (`revision_figures.py`).
Gate-to-wire time is not observable (no DPDK transmit timestamp on this NIC); the release-to-receiver
delay is reported instead. The B3 video flow is a constant-rate stream at the mean rate of the
original trace.

Run: [docs/campaigns.md](../../docs/campaigns.md) · Reproduce: [docs/reproduce.md](../../docs/reproduce.md)
