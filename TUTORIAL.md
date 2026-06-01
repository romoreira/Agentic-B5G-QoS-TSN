# TUTORIAL — SliceTAS Phase 1 (end-to-end reachability)

This tutorial takes you from a clean checkout to a working **passthrough**
SliceTAS plugin inserted into the BESS-UPF, validated end-to-end with TRex.

Phase 1 goal: prove the plugin **compiles, loads, inserts into the UPF uplink
egress on a dedicated worker, and forwards traffic to N6 without breaking
anything**. No gating/dummy yet — that comes in later phases. The scaffolding
for queues, QFI classification, gates and the ring is already in the code,
inactive behind a `passthrough_` flag.

> **What this package contains**
> ```
> slicetas-pack/
> ├── plugin/slice_tas/            # the BESS plugin (drop into bess/plugins/)
> │   ├── modules/slice_tas.{h,cc} # module: Phase-1 passthrough + scaffolding
> │   ├── protobuf/slice_tas_msg.proto
> │   └── bessctl_conf/slice_tas.bess   # isolated module test (no UPF)
> ├── upf_patches/
> │   ├── PATCH_INSTRUCTIONS.txt    # exact edits (manual reference)
> │   └── apply_patch.sh            # idempotent applier for up4.bess + upf.jsonc
> ├── trex/
> │   ├── setup_pfcpsim.sh          # PFCP sessions (your MBR-modify flow preserved)
> │   └── trex_reachability.py      # Phase-1 reachability test (1 GTP-U flow)
> ├── receiver/                     # (placeholder for later-phase RX timestamping)
> └── docs/ROADMAP.md               # full multi-phase plan
> ```

---

## 0. Important ground rules (read first)

1. **Do NOT delete the original UPF image.** You will build a NEW image
   (`upf-bess:slicetas`) and run a NEW container. The original
   `upf-bess:2.4.2-dev-mlx5` stays untouched so you can compare
   enhanced-vs-basic later. We also `docker commit` the running container as a
   snapshot before stopping it.
2. **pfcpsim is unchanged.** SliceTAS sits *after* FAR in the pipeline, so PFCP
   session create/modify (including your MBR-modify patch) works exactly as
   before. Keep using your `pfcpsim:patched` image.
3. **The BESS core is never modified.** SliceTAS is an out-of-tree plugin under
   `bess/plugins/slice_tas/`. BESS auto-discovers it at build.
4. **All in one ZIP, then `scp` to the TRex host** (which controls the UPF
   sessions). The build itself runs wherever you build Docker images.

---

## 1. Clone the repos (recursively)

On your build machine:

```bash
# UPF (datapath repo: Dockerfile, Makefile, conf/)
git clone --recurse-submodules https://github.com/omec-project/upf.git
cd upf

# BESS source, cloned INSIDE upf/ so the Dockerfile can use it locally
git clone --recurse-submodules https://github.com/omec-project/bess.git
cd ..
```

> `--recurse-submodules` pulls everything the repos reference. If a repo has no
> submodules the flag is harmless.

---

## 2. Drop the SliceTAS plugin into BESS

```bash
# from this package:
mkdir -p upf/bess/plugins
cp -r slicetas-pack/plugin/slice_tas upf/bess/plugins/slice_tas

# sanity: the three files must be there
ls upf/bess/plugins/slice_tas/modules    # slice_tas.cc  slice_tas.h
ls upf/bess/plugins/slice_tas/protobuf   # slice_tas_msg.proto
```

**Why `bess/plugins/`?** BESS's `env/Dockerfile` runs an auto-discovery step:
it finds every directory under `plugins/` and adds `--plugin <dir>` to the
build. So just being present here is enough — no core edits, no Makefile edits.

> If you ever build BESS *outside* Docker to test the module alone:
> ```bash
> cd upf/bess
> ./build.py --plugin plugins/slice_tas
> ./bessctl/bessctl run plugins/slice_tas/bessctl_conf/slice_tas
> ```
> This validates the module loads and forwards (Source→SliceTAS→Measure→Sink),
> with the task pinned to its own worker — before touching the UPF.

---

## 3. Make sure the plugin is compiled into the image

The UPF `Dockerfile` copies a **pre-built** BESS from the `bess-build` stage.
The plugin must be present **when that BESS image is built**. Two ways:

### Option A (recommended): build BESS with the plugin, then the UPF image

If your `upf/Dockerfile` builds BESS from the local `bess/` tree, the plugin in
`bess/plugins/slice_tas` is picked up automatically. Confirm the Dockerfile’s
bess stage uses the local tree (look for a `COPY bess` / local build); if it
pulls a pinned pre-built `bess_build` image instead, switch that stage to build
from the local `bess/` (the project’s developer-guide documents this:
replace the remote `bess` fetch with `COPY bess/ .` so your `plugins/` are
included).

### Option B: verify after build

After building, check the module exists in the image (see §5 validation).

---

## 4. Build the new UPF image (original preserved)

```bash
cd upf

# Build ONLY the bess target, tagged so the original is untouched.
DOCKER_TAG=slicetas DOCKER_TARGETS=bess make docker-build
# → produces image  upf-bess:slicetas   (your original upf-bess:2.4.2-dev-mlx5 stays)
```

> If your Makefile names images differently, the key idea is: **new tag, new
> image**. Never overwrite `upf-bess:2.4.2-dev-mlx5`.

---

## 5. Apply the UPF config patch (workers=2 + insert SliceTAS)

```bash
# from this package, point the applier at the UPF conf dir you will mount/use:
chmod +x slicetas-pack/upf_patches/apply_patch.sh
./slicetas-pack/upf_patches/apply_patch.sh upf/conf

# review the diff
diff -u upf/conf/up4.bess.orig upf/conf/up4.bess
diff -u upf/conf/upf.jsonc.orig upf/conf/upf.jsonc
```

This makes exactly two changes (see `PATCH_INSTRUCTIONS.txt` for the manual
form):

1. `upf.jsonc`: `"workers": 1` → `"workers": 2` (dedicate a core to the ring).
2. `up4.bess`: insert `sliceTAS::SliceTAS(...)` between
   `executeFAR:farForwardUAction` and `ports[core].rtr`, then
   `sliceTAS.attach_task(wid=1)`.

---

## 6. Snapshot the running UPF, then switch to the new one

```bash
# 6a. snapshot the CURRENT running bess container (rollback safety)
sudo docker commit bess bess:pre-slicetas

# 6b. stop the current UPF container (image is preserved; only stopped)
sudo docker stop pfcpiface bess-routectl bess || true

# 6c. start the NEW bess container from the slicetas image, mounting the
#     patched conf. Mirror however your original 'bess' container was run
#     (same NICs/PCI, same DPDK args), only changing the IMAGE and CONF.
#     Example shape (adapt to your actual run/compose):
#
#   sudo docker run -d --name bess \
#     <same --privileged / --network / --device / hugepages / -v as before> \
#     -v $(pwd)/upf/conf:/opt/bess/bessctl/conf \
#     upf-bess:slicetas -grpc-url=0.0.0.0:10514
#
# Then bring up routectl + load pipeline + pfcpiface as your bring-up script does:
sudo docker start bess-routectl
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
sudo docker start pfcpiface
```

> Keep your existing `upf_bringup.sh` flow; only the image of the `bess`
> container changes (`upf-bess:slicetas` instead of the original).

---

## 7. Validate the module is loaded and on a dedicated worker

```bash
# module present?
sudo docker exec bess bessctl show module sliceTAS
# → should print the SliceTAS module with its GetDesc() counters (seen/fwd/...)

# pipeline shows it inserted before the core port?
sudo docker exec bess bessctl show pipeline | grep -i sliceTAS

# dedicated worker: sliceTAS alone on worker 1?
sudo docker exec bess bessctl show tc
# → worker 1 should list ONLY the SliceTAS task; worker 0 keeps the originals
```

If `show module sliceTAS` errors with "no such module", the plugin was not
compiled into the image — revisit §3/§4 (the plugin must be present when BESS
is built).

---

## 8. Create PFCP sessions (unchanged flow)

On the **TRex host**:

```bash
chmod +x slicetas-pack/trex/setup_pfcpsim.sh
./slicetas-pack/trex/setup_pfcpsim.sh
# (uses your pfcpsim:patched image; MBR-modify via 'session modify' still works)
```

---

## 9. Run the Phase-1 reachability test (TRex)

On the **TRex host**:

```bash
export PYTHONPATH=/opt/trex/v3.08/automation/trex_control_plane/interactive:$PYTHONPATH
python3 slicetas-pack/trex/trex_reachability.py --duration 10 --mbps 50
```

**PASS** when the script prints `PASS: traffic flows through SliceTAS ...`,
i.e. RX/TX ratio > 0.90 on N6. Cross-check the module counters:

```bash
sudo docker exec bess bessctl show module sliceTAS
# seen and fwd should both have advanced by ~the number of forwarded packets
```

If RX is zero: check that sessions exist (§8), that `sliceTAS` is in the
pipeline (§7), and that the egress is not being throttled below your offered
rate.

---

## 10. Rollback (any time)

```bash
# restore original conf
cp upf/conf/up4.bess.orig  upf/conf/up4.bess
cp upf/conf/upf.jsonc.orig upf/conf/upf.jsonc

# or revert to the snapshot container/image entirely
sudo docker stop bess && sudo docker rm bess
sudo docker run -d --name bess <original args> upf-bess:2.4.2-dev-mlx5 ...
```

---

## 11. What changed vs. stock UPF (summary of modifications)

```text
NEW (out-of-tree plugin, no core edits):
  bess/plugins/slice_tas/modules/slice_tas.h     — task module, scaffolding for
                                                    qfi queues / gates / ring
  bess/plugins/slice_tas/modules/slice_tas.cc    — Phase-1 passthrough in
                                                    ProcessBatch; RunTask alive,
                                                    block=false; later-phase
                                                    logic stubbed in place
  bess/plugins/slice_tas/protobuf/slice_tas_msg.proto — SliceTASArg (flows, gcl,
                                                    dummy_mode, clock_mode)
  bess/plugins/slice_tas/bessctl_conf/slice_tas.bess  — isolated module test

EDITED (UPF config only):
  conf/upf.jsonc : "workers" 1 -> 2  (dedicate a core to the ring)
  conf/up4.bess  : executeFAR:farForwardUAction
                     -> sliceTAS::SliceTAS(...) -> ports[core].rtr
                   sliceTAS.attach_task(wid=1)

UNCHANGED:
  BESS core, pfcpsim/pfcpctl flow (incl. your MBR-modify), original UPF image.
```

---

## 12. Next phases (see docs/ROADMAP.md)

```text
Phase 2  QFI classification: flip passthrough off for enqueue; count per queue.
Phase 3  Logical ring: RunTask drains queues, block=false continuous loop.
Phase 4  Physical dummy: emit marked dummies; drop at first hop; report overhead.
Phase 5  Time-aware gates: per-QFI windows, deadlines; periodic TRex + payload TS;
         measure per-flow at the RECEIVER (inner IP + HW timestamp).
Phase 6  Compare enhanced (SliceTAS) vs basic (bess:pre-slicetas) under the same
         bottleneck and multi-deadline workload.
```
