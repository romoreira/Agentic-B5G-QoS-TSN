Receiver-side measurement (later phases — Phase 5+).

Phase 1 reachability does NOT need this; trex_reachability.py uses TRex
counters. From Phase 5 (time-aware gates), per-flow metrics must be measured
at the RECEIVER, because:
  - TRex PG IDs do not survive GTP-U decapsulation (RX cannot reattribute).
  - The BESS internal Measure module aggregates per packet, not per flow.

Plan for this directory (to be built in Phase 5):
  - rx_capture.py : capture on N6 RX, identify flow by INNER IP (10.250.0.x),
                    read TX timestamp embedded in the payload, compute latency
                    and PDV per flow; use NIC hardware timestamp (enp8s0np0 has
                    PTP Hardware Clock / PHC 1, per ethtool -T) when available.
  - emit CSVs: rx_packets.csv, flow_metrics.csv, gate_metrics.csv.

Left as a stub on purpose: Phase 1 is reachability only.
