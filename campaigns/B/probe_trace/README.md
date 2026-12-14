# 🔎 Per-probe instrumentation

Every probe is followed from TRex transmission, through TasQueue, to the NIC hardware receive
timestamp, and joined by a 32-bit probe ID.

| Piece | File | Role |
|---|---|---|
| Probe format and parser | `upf/bess-custom/core/modules/tas_probe.h` | 16-byte header at the start of the inner UDP payload: `"TSNP"`, version, qfi_hint, run_tag, probe_id; parses N3 (GTP-U) and N6 frames |
| Trace format | `upf/bess-custom/core/modules/tas_trace_format.h` | 48-byte record per packet, 128-byte file header |
| TasQueue trace | `tas_queue.{h,cc}`, `module_msg.proto` | one record at the terminal outcome: released, released_late, passthrough, drop_late, drop_queue_full, drop_unknown_class, drop_no_schedule |
| Generator | `pfcpsim-trex-lab/trex_probe.py`, `fabric/capture_probes.py` | probe_id = `(session << 26) \| (phase_stream << 20) \| n` |
| UPF control | `upf/tas-trace.sh` | `start · stop · status · dump · free · snapshot` |
| Joiner | `join_probe_trace.py`, `probe_trace_lib.py` | TX pcapng + trace + RX pcap → `packets.csv`, `validation.json` |
| Single validation run | `preflight_probe_trace.sh` | one small run on node-ue |
| Offline test | `tests/test_end_to_end.py` | no TRex or BESS needed |

## ⏲️ Definitions

| Field | Meaning |
|---|---|
| `q_ns` | `CLOCK_REALTIME` on node-upf when `ProcessBatch` received the batch |
| `r_ns` | `CLOCK_REALTIME` at the `RunTask` dequeue decision, shared by the burst (≤ 32); `= q_ns` in passthrough |
| `hold_ns` | `r_ns − q_ns` |
| `rx_ns` | RETURN NIC hardware receive timestamp (PHC disciplined to `CLOCK_REALTIME`) |
| `release_to_rx_ns` | `rx_ns − r_ns`: downstream BESS modules, N6 TX, link and RX NIC (not gate-to-wire) |
| phase | `(t + phase_offset_ns) mod hyperperiod`, as `TasQueue::PhaseNs` |

## ⚙️ Behaviour

- The trace buffer never wraps: when full, events increment `overflow`; the joiner rejects runs with `overflow > 0`.
- Packets still queued when the trace stops have no record (`trace_status.backlog`); stop after traffic drains.
- With the trace off the datapath cost is one atomic load per batch; with it on, one header parse, one `fetch_add` and one 48-byte store per packet.
- Both UDP checksums are 0 (valid for IPv4) so TRex can rewrite the payload.
- TasQueue classifies by the PDR `qfi` metadata; `qfi_hint` is informational.

## ▶️ Use

```bash
python3 campaigns/B/probe_trace/tests/test_end_to_end.py          # offline, any Linux box (g++, scapy)
bash campaigns/B/probe_trace/preflight_probe_trace.sh             # node-ue, testbed up
```

The preflight prints `RESULT: PASS` when every transmitted probe has exactly one terminal
record, every forwarded probe is received once, the trace did not overflow and the
release-to-receiver median is plausible.
