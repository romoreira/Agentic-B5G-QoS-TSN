# Per-packet probe ID and TasQueue trace (v3 instrumentation)

Status: **implemented and tested offline; not yet built, deployed or run on
FABRIC.** Nothing here changes the scheduler, the schedule, PFCP or the v2
image. The completed `conformance_20261210T193954Z` data is untouched.

## What it adds

| Piece | File | Role |
| --- | --- | --- |
| Probe format + parser | `upf/bess-custom/core/modules/tas_probe.h` | 16-byte header at the start of the inner UDP payload: `"TSNP"`, version, qfi_hint, run_tag, probe_id. Parses N3 (GTP-U, with or without extension headers) and N6 (decapsulated) frames. |
| Trace layout | `upf/bess-custom/core/modules/tas_trace_format.h` | 48-byte record, 128-byte file header. |
| TasQueue trace | `tas_queue.{h,cc}`, `module_msg.proto` | One record per packet at its **terminal** outcome: released, released_late, passthrough, drop_late, drop_queue_full, drop_unknown_class, drop_no_schedule. |
| Generator | `pfcpsim-trex-lab/trex_probe.py`, `fabric/capture_probes.py` | Same sessions/TEIDs/addresses as `trex_tas.py`. Same frame size by default. TRex field engine writes `probe_id = (session << 28) + n`. |
| UPF control | `upf/tas-trace.sh` | `start / stop / status / dump / free / snapshot`. |
| Joiner | `experiments/reviewer_campaigns/probe_trace/join_probe_trace.py` | Joins TX pcapng + trace + RX pcap by `(run_tag, probe_id)`, writes `packets.csv` and `validation.json`. |
| Preflight | `.../probe_trace/preflight_probe_trace.sh` | One small validation run on node-ue. |
| Offline test | `.../probe_trace/tests/test_end_to_end.py` | Runs without TRex or BESS. |

`capture_3classes.py` and `trex_tas.py` are unchanged.

## Definitions (use these names in the paper)

- `q_ns`: CLOCK_REALTIME on node-upf when TasQueue::ProcessBatch received the
  batch. It is read once per batch and is the same value v2 writes to
  `tas_enqueue_ns`.
- `r_ns`: CLOCK_REALTIME on node-upf at the RunTask **dequeue decision**. It
  is read once per RunTask call and shared by the whole burst (≤ 32
  packets). `burst_pos` gives the order within the burst. For passthrough,
  `r_ns = q_ns`; for drops before enqueue, `r_ns = 0`.
- `hold_ns = r_ns − q_ns`. This is the same arithmetic as v2's
  `hold_ns_sum`.
- `release_to_rx_ns = rx_ns − r_ns`. This spans the dequeue decision to the
  UE RETURN hardware RX timestamp, so it includes the downstream BESS
  modules, N6 NIC TX, the link and the RX NIC. **It is not gate-to-wire.**
- Phases use the same arithmetic as `TasQueue::PhaseNs`
  (`(t + phase_offset_ns) mod hyperperiod`).

Design choices you should know about:

- **The buffer never wraps.** When it is full, events increment `overflow`
  and are not recorded. The joiner fails the run if `overflow > 0` or
  `unwritten > 0`.
- **Packets still queued when the trace stops have no record.**
  `trace_status.backlog` reports them. Stop only after traffic has drained.
- **Datapath cost when the trace is off:** one atomic load per batch. When
  it is on, each packet adds one header parse (Ethernet, IPv4, UDP and,
  when present, GTP-U), one `fetch_add` and one 48-byte store. Passthrough mode also adds one
  `clock_gettime` per batch, which v2 does not do there. Measure overhead in
  `process_cycles`/`task_cycles` with the trace on and off before using
  traced runs for CPU claims.
- **Both UDP checksums are sent as 0.** IPv4 allows this, and it keeps them
  valid while TRex rewrites the payload. BESS `L4Checksum` in software mode
  accepts 0 (`core/utils/checksum.h`). The repo's `upf.jsonc` has
  `hwcksum: false`. The preflight records `accessRxL4Cksum` before and after
  so you can confirm that gate 1 (fail) did not grow.
- **TasQueue reads only the probe ID.** Classification still uses the PDR
  `qfi` metadata. `qfi_hint` is informational.

## 1. Offline test (any Linux box with g++ and scapy)

```bash
python3 experiments/reviewer_campaigns/probe_trace/tests/test_end_to_end.py
```

Expected ending: `ALL TESTS PASSED`. The test checks C++/Python parser
agreement on N3, N6 and PSC frames. It also checks that the joiner passes a
clean run and fails four injected faults: lost RX, overflow, duplicate TX,
and a dropped probe seen at RX.

## 2. Build the v3 image (node-upf)

Use a **new tag**. Do not touch `2.4.4-tas-ptp-realtime-v2-mlx5`.

```bash
cd ~/Agentic-B5G-QoS-TSN
git fetch origin
git checkout -b instr/probe-trace-v3 origin/docs/ptp-reproducibility
git am ~/0001-*.patch        # the patch file delivered with this README

W=~/bess-tas-ptp-build
# (a) The worktree must still hold exactly the v2 sources; otherwise stop.
for f in core/modules/tas_queue.cc core/modules/tas_queue.h \
         core/modules/qos.cc core/modules/qos.h protobuf/module_msg.proto; do
  git show docs/ptp-reproducibility:upf/bess-custom/$f | cmp -s - "$W/$f" \
    && echo "same  $f" || echo "DIFF  $f"
done
```

If any line says `DIFF`, stop and send that output before continuing.

```bash
# (b) Copy the v3 sources and build in a distinct image.
cp upf/bess-custom/core/modules/{tas_queue.cc,tas_queue.h,tas_probe.h,tas_trace_format.h} \
   "$W/core/modules/"
cp upf/bess-custom/protobuf/module_msg.proto "$W/protobuf/"
(cd "$W" && sudo docker build --network host -f env/Dockerfile \
   --target bess-build -t tas-upf-bess-build:ptp-realtime-v3-trace .)

# (c) Extract bessd and the matching Python protobuf module.
cid=$(sudo docker create tas-upf-bess-build:ptp-realtime-v3-trace)
sudo docker cp "$cid:/bin/bessd" upf/image-tas/bessd
sudo docker cp "$cid:/opt/bess/pybess/builtin_pb/module_msg_pb2.py" upf/image-tas/module_msg_pb2.py
sudo docker rm "$cid"
sudo chown "$(id -u):$(id -g)" upf/image-tas/bessd upf/image-tas/module_msg_pb2.py
sha256sum upf/image-tas/bessd upf/image-tas/module_msg_pb2.py

# (d) Package and publish under the new tag (setup-upf.sh pulls the tag).
T=moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5
(cd upf/image-tas && sudo docker build -t "$T" .)
sudo docker push "$T"
```

Commit the regenerated `upf/image-tas/module_msg_pb2.py`. Do **not** commit
`bessd`, which is about 102 MB.

## 3. Deploy and preflight

On node-upf, deploy with the same procedure that produced `UPF/TAS side
ready` for v2, using `MLX5_BESS_IMAGE=$T`. Then run:

```bash
sudo -n docker inspect bess --format '{{.Config.Image}} {{.Image}}'
bash upf/tas-trace.sh status     # must return a TraceStatus, enabled=false
```

Restore the scheduler mode you want with `upf/configure-tas.sh`. That is
your deliberate mutation; the preflight does not change the mode.

On node-ue, with TRex running and PFCP sessions present, run:

```bash
cd ~/Agentic-B5G-QoS-TSN
bash experiments/reviewer_campaigns/probe_trace/preflight_probe_trace.sh
```

The preflight always captures in TX-only mode (`--tx-only`), like the
node-ue `capture_3classes.py`, because RETURN RX comes from the Linux NIC.
To reproduce the E1 operating point, pass the same staggering:
`PHASE_STREAMS=<n> PPS=<pps> TOTAL=<total> bash .../preflight_probe_trace.sh`.
Each phase stream gets its own ID block,
`(session << 28) | (phase << 20) | n`.

**Acceptance (100 probes × 3 QFIs):** `RESULT: PASS`. That means
`tx == expected`, every TX ID has exactly one terminal record,
`rx == forwarded`, there are no duplicates, `overflow = unwritten = 0`, and
the `release_to_rx` median is plausible. If `release_to_rx_plausible` fails
with a median near ±37 s, the RETURN PHC is on TAI. Rerun the joiner with
`--rx-offset-ns`; the value is recorded and is not a silent correction.

`every_tx_has_one_terminal_record` is strict on purpose. Any TX probe that
never reaches TasQueue fails it. That covers drops upstream of TasQueue:
checksum sinks, PDR miss, the slice/QER policer, and NIC RX. In the
preflight there should be none. Under overload, such IDs are expected. They
must then be reconciled with those per-run counters, which is the separate
loss-accounting item.

Run it once in `tas` and once in `passthrough` before scaling up. Then
repeat at the campaign rate, with `CAPACITY` above `3 × TOTAL`, and confirm
that `overflow = 0` still holds.
