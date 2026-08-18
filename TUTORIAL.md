# TAS-UPF Recovery and Experiment Setup Tutorial

**Branch:** `tas-upf-rebuild`  
**Environment:** FABRIC, Ubuntu 22.04, NVIDIA/Mellanox ConnectX-6, OMEC BESS-UPF, pfcpsim, Cisco TRex STL  
**Purpose:** rebuild the complete working TAS-UPF experiment after loss of the UE and UPF machines.

---

## 1. What this tutorial guarantees

This branch is intended to be the recovery point for the current TAS-UPF implementation. If the FABRIC VMs are deleted, corrupted, or replaced, the experiment can be restored from two persistent locations:

1. **GitHub**: source code, configuration, helper scripts, PFCP/TRex profiles, the TAS scheduler source, and the UPF setup logic.
2. **Docker Hub**: the already validated custom BESS runtime image containing TasQueue, Qos `read_stats`, the generated protobuf support, the modified `up4.bess`, MLX5 runtime support, and the preserved `sequential_update.so` module.

Validated BESS image:

```text
moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
```

Validated image digest from the August 18, 2026 publication:

```text
sha256:a049f09c6f3bf974c2cc06a542bb975a13c249307deda1755b2f346a22c5744f
```

PFCP image used by the setup:

```text
moreirar/upf-pfcp:2.4.4-slice-metrics
```

pfcpsim image used by the UE side:

```text
moreirar/pfcpsim:patched
```

### Important reproducibility boundary

For **machine-loss recovery**, GitHub + Docker Hub are sufficient: a new pair of FABRIC nodes can pull the validated images and restore the experiment.

The repository also stores the custom BESS source files under `upf/bess-custom/`. However, the current `upf/image-tas/Dockerfile` is an artifact-packaging Dockerfile: it expects a previously compiled `bessd`. The 102 MB compiled binary is intentionally not committed to Git. Therefore, if Docker Hub were also lost, a fully independent source-only rebuild of the exact image still requires reconstructing the BESS build step. This does not block normal disaster recovery while the published Docker image exists.

---

## 2. Repository layout

The recovery branch intentionally contains only the current TAS-UPF rebuild, not the historical contents of `main`.

```text
Agentic-B5G-QoS-TSN/
├── README.md
├── TUTORIAL.md
├── fabric-topology.env
├── prepare-ue.sh
├── prepare-upf.sh
├── setup-trex-v3.08.sh
├── setup-ue-trex-loopback.sh
├── pfcpsim-trex-lab/
│   ├── slices.env
│   ├── start-slices.sh
│   ├── stop-slices.sh
│   ├── status-slices.sh
│   ├── trex_slice1.py
│   ├── trex_tas.py
│   ├── capture-return.sh
│   └── watch-return.sh
└── upf/
    ├── setup-upf.sh
    ├── configure-tas.sh
    ├── bess-upf/
    ├── bess-custom/
    │   ├── core/modules/
    │   │   ├── qos.cc
    │   │   ├── qos.h
    │   │   ├── tas_queue.cc
    │   │   └── tas_queue.h
    │   └── protobuf/
    │       └── module_msg.proto
    └── image-tas/
        ├── Dockerfile
        ├── module_msg_pb2.py
        ├── up4.bess
        └── .gitignore
```

`upf/configure-tas.sh` installs the currently validated three-class schedule and places TasQueue in TAS mode. `prepare-upf.sh` restores the UPF and then applies that schedule. `prepare-ue.sh` restores the UE/PFCP side and applies the QER/MBR fix required for correct QFI classification.

---

## 3. Physical topology expected by the experiment

The experiment uses three logical links between two FABRIC nodes.

```text
node-ue                                      node-upf

N3 / TRex  --------------------------------  N3 / BESS
10.10.10.2                                   10.10.10.1

RETURN     --------------------------------  core/N6 logical egress
10.20.20.2                                   10.20.20.1

CTRL/PFCP ---------------------------------  CTRL/PFCP
10.30.30.2                                   10.30.30.1
```

There is no independent MEC workload in the current loopback experiment. The OMEC logical core/N6 output is mapped onto the physical RETURN link back to the UE node.

The last validated FABRIC topology used:

```text
UE N3      10.10.10.2/24
UPF N3     10.10.10.1/24
UE RETURN  10.20.20.2/24
UPF RETURN 10.20.20.1/24
UE CTRL    10.30.30.2/24
UPF CTRL   10.30.30.1/24
```

### Do not blindly reuse old NIC MAC addresses

A newly allocated FABRIC slice can assign different NIC names and MAC addresses. `fabric-topology.env` must describe the **new** FABRIC allocation. The setup scripts can recover Linux interface names from MAC addresses, but they cannot infer a new MAC if the topology file contains a MAC from an old deleted VM.

Before recovery, regenerate or update `fabric-topology.env` from the FABRIC notebook/API used to create the new slice.

At minimum verify:

```text
UE_N3_CIDR, UE_N3_IP, UE_N3_IFACE, UE_N3_MAC
UE_RET_CIDR, UE_RET_IP, UE_RET_IFACE, UE_RET_MAC
UE_CTRL_CIDR, UE_CTRL_IP, UE_CTRL_IFACE, UE_CTRL_MAC
UPF_N3_CIDR, UPF_N3_IP, UPF_N3_IFACE, UPF_N3_MAC
UPF_RET_CIDR, UPF_RET_IP, UPF_RET_IFACE, UPF_RET_MAC
UPF_CTRL_CIDR, UPF_CTRL_IP, UPF_CTRL_IFACE, UPF_CTRL_MAC
```

---

## 4. Fresh clone on both machines

Run the same clone on **node-upf** and **node-ue**.

```bash
cd ~
git clone --branch tas-upf-rebuild --single-branch \
  https://github.com/romoreira/Agentic-B5G-QoS-TSN.git
cd ~/Agentic-B5G-QoS-TSN
```

Confirm the branch:

```bash
git status --short --branch
```

Expected branch:

```text
## tas-upf-rebuild...origin/tas-upf-rebuild
```

Copy or regenerate the current FABRIC topology into:

```text
~/Agentic-B5G-QoS-TSN/fabric-topology.env
```

Then make the recovery helpers executable:

```bash
chmod +x prepare-upf.sh prepare-ue.sh setup-trex-v3.08.sh \
  setup-ue-trex-loopback.sh upf/setup-upf.sh upf/configure-tas.sh
```

---

## 5. Restore node-upf first

Always bring the UPF up before creating PFCP sessions from the UE side.

On **node-upf**:

```bash
cd ~/Agentic-B5G-QoS-TSN
./prepare-upf.sh
```

This wrapper performs the following recovery chain:

1. Uses the current `fabric-topology.env`.
2. Removes the repository's disposable OMEC UPF source snapshot if it is not a real Git checkout.
3. Runs `upf/setup-upf.sh`.
4. Installs required Ubuntu, Docker, RDMA, MLX5, hugepage, networking, and helper dependencies.
5. Resolves the N3, RETURN/core, and CTRL interfaces using the topology MAC addresses.
6. Obtains the pinned OMEC UPF source needed for `route_control.py`.
7. Pulls the custom BESS and PFCP images.
8. Generates `upf.jsonc`, `docker-compose-dpdk.yml`, `upf.env`, and runtime helper scripts.
9. Starts BESS, `pfcpiface`, and route control when `START_UPF=1`.
10. Calls `upf/configure-tas.sh tas`.
11. Installs the validated three-class TAS schedule.
12. Resets TasQueue statistics and prints the current schedule and status.

The default BESS image is:

```text
moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
```

To force the exact published BESS artifact by digest, recovery can be started with:

```bash
MLX5_BESS_IMAGE='moreirar/upf-bess@sha256:a049f09c6f3bf974c2cc06a542bb975a13c249307deda1755b2f346a22c5744f' \
  ./prepare-upf.sh
```

### Check the runtime

```bash
sudo docker ps
```

Expected core containers include:

```text
bess
pfcpiface
bess-routectl
```

Confirm TasQueue exists:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl show mclass TasQueue
```

Confirm the schedule:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_schedule EmptyArg
```

Confirm status:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

---

## 6. Validated TAS schedule

`upf/configure-tas.sh tas` installs this schedule:

```text
hyperperiod = 1,000,000 ns = 1 ms
slot        = 1,000 ns = 1 us
phase       = 0
queue       = 4096 packets per class
max hold    = 2 ms
```

Classes:

```text
QFI 1 -> class 1 -> [0,       333,000) ns
QFI 2 -> class 2 -> [333,000, 666,000) ns
QFI 3 -> class 3 -> [666,000, 1,000,000) ns
```

Modes supported by the module:

```text
PASSTHROUGH      0
QUEUE_DRAIN      1
STRICT_PRIORITY  2
TAS              3
```

Change mode with:

```bash
./upf/configure-tas.sh passthrough
./upf/configure-tas.sh drain
./upf/configure-tas.sh strict
./upf/configure-tas.sh tas
```

The `tas` option also reinstalls the validated schedule.

---

## 7. Restore node-ue and PFCP

After node-upf is running, use **node-ue**.

```bash
cd ~/Agentic-B5G-QoS-TSN
./prepare-ue.sh
```

`prepare-ue.sh` runs the original UE bootstrap and then applies an important PFCP/QER classification fix.

### Why the wrapper is necessary

The original generated session command used the same MBR for the session QER and the application QER. In the OMEC UPF session-QER selection logic, equality can allow an application QER to be selected as the session QER. In the failed TAS test this caused QFI metadata to remain 0 at the TasQueue classifier and all packets became `unknown_class_drops`.

The validated fix is:

```text
session MBR = 1,000,000 kbps
application MBR = 999,999 kbps
```

The difference is operationally negligible for this experiment but removes the classification ambiguity. `prepare-ue.sh` applies the fix and recreates all three PFCP sessions.

Expected logical classes:

```text
class 1: baseID / UL TEID = 1,  QFI = 1, UE = 17.0.1.1
class 2: baseID / UL TEID = 11, QFI = 2, UE = 17.0.2.1
class 3: baseID / UL TEID = 21, QFI = 3, UE = 17.0.3.1
```

Check PFCP from the UE:

```bash
./pfcpsim-trex-lab/status-slices.sh
```

Check the critical QER result on **node-upf**:

```bash
sudo docker logs pfcpiface 2>&1 | grep 'session QER found' | tail -n 6
```

The expected session QER is:

```text
session QER found. QER ID: 0
```

for all three sessions.

---

## 8. Install TRex v3.08 on node-ue

The repository now contains a recovery helper for the traffic generator:

```bash
cd ~/Agentic-B5G-QoS-TSN
./setup-trex-v3.08.sh
```

The helper:

1. Installs the user-space RDMA/MLX5 dependencies required for ConnectX NICs.
2. Loads the relevant MLX5/RDMA modules when available.
3. Finds the UE N3 and RETURN interfaces by MAC address.
4. Resolves their PCI addresses.
5. Downloads Cisco TRex v3.08 from the official release server.
6. Extracts the release under `/opt/trex`.
7. Creates `/opt/trex-current` as a stable symlink.
8. Generates `/etc/trex_cfg.yaml` with two ports:
   - port 0 = N3 transmit side
   - port 1 = RETURN receive side
9. Uses the topology MAC addresses for deterministic L2 forwarding.

The current Cisco TRex repository reports `v3.08` in its `VERSION` file. The official TRex documentation also supports downloading a specific version using the `vX.XX.tar.gz` release path.

### TRex configuration expected

Conceptually, the generated configuration is:

```yaml
- version: 2
  port_limit: 2
  port_mtu: 1500
  interfaces: ['<N3-PCI>', '<RETURN-PCI>']

  port_info:
    - src_mac: [<UE-N3-MAC>]
      dest_mac: [<UPF-N3-MAC>]

    - src_mac: [<UE-RETURN-MAC>]
      dest_mac: [<UPF-RETURN-MAC>]
```

Inspect it with:

```bash
cat /etc/trex_cfg.yaml
```

---

## 9. Start TRex

Use two terminals on **node-ue**.

### Terminal UE-1: TRex server

```bash
cd /opt/trex-current
sudo ./t-rex-64 -i --stl --no-ofed-check
```

Expected result: two 100 Gb/s ports appear UP when the same ConnectX-6 topology is used.

### Terminal UE-2: TRex console

```bash
cd /opt/trex-current
./trex-console
```

The prompt should become:

```text
trex>
```

Clear counters before every clean experiment:

```text
clear
```

---

## 10. Clean single-class smoke test

Before traffic, reset TasQueue counters on **node-upf**:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue reset_stats EmptyArg
```

At `trex>` on **node-ue**:

```text
start -p 0 -f /home/ubuntu/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab/trex_tas.py -t --session 1 --pps 100 --total 100
```

Then on **node-upf**:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

The already validated QFI-1 result was:

```text
packets_seen:     100
packets_enqueued: 100
packets_released: 100
unknown_class_drops: 0
```

Class 1:

```text
enqueued:       100
released:       100
peak_occupancy: 1
hold_ns_sum:    18177975
hold_ns_max:    664079
```

Average scheduler hold time in that run was approximately 181.8 us and the maximum was approximately 664.1 us. A maximum close to 667 us is consistent with a QFI-1 gate that is open for the first 333 us of a 1 ms hyperperiod.

---

## 11. Clean three-class TAS test

This is the next key functional validation after disaster recovery.

### Step A: clear TRex

At `trex>`:

```text
clear
```

### Step B: reset TasQueue statistics

On **node-upf**:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue reset_stats EmptyArg
```

### Step C: send all three classes

At `trex>`:

```text
start -p 0 -f /home/ubuntu/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab/trex_tas.py -t --session all --pps 100 --total 100
```

The intended interpretation is 100 packets per class, therefore 300 experiment packets in total.

### Step D: inspect TasQueue

On **node-upf**:

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

Expected if all three QFI mappings are correct:

```text
packets_seen       = 300
packets_enqueued   = 300
packets_released   = 300
unknown_class_drops = 0

class 1: enqueued=100 released=100
class 2: enqueued=100 released=100
class 3: enqueued=100 released=100
```

### Step E: inspect TRex physical return

The TRex server statistics should show the 300 N3 transmissions on port 0 and approximately 300 corresponding RETURN packets on port 1, plus any low-rate background traffic. Always clear the TRex counters immediately before the experiment so old packets do not contaminate this check.

---

## 12. Optional physical capture without relying on TRex RX statistics

The repository retains RETURN capture helpers for a kernel-owned RETURN interface.

On node-ue:

```bash
./pfcpsim-trex-lab/watch-return.sh slice1
```

or:

```bash
./pfcpsim-trex-lab/capture-return.sh slice1 10
```

When TRex owns the RETURN port directly, use TRex's port statistics instead of `tcpdump` on that port.

---

## 13. Start and stop PFCP sessions manually

All sessions:

```bash
./pfcpsim-trex-lab/start-slices.sh all
```

Stop and remove sessions:

```bash
./pfcpsim-trex-lab/stop-slices.sh all
```

Status:

```bash
./pfcpsim-trex-lab/status-slices.sh
```

Do not restore the application MBR to the same value as the session MBR. The validated session-QER behavior depends on the one-kbps separation applied by `prepare-ue.sh`.

---

## 14. Useful UPF/TAS commands

### TasQueue module definition

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl show mclass TasQueue
```

### Current schedule

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_schedule EmptyArg
```

### Current statistics

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

### Reset statistics

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue reset_stats EmptyArg
```

### Reapply TAS schedule

```bash
./upf/configure-tas.sh tas
```

### Passthrough baseline

```bash
./upf/configure-tas.sh passthrough
```

### Strict-priority baseline

```bash
./upf/configure-tas.sh strict
```

### Queue-drain mode

```bash
./upf/configure-tas.sh drain
```

---

## 15. Docker recovery checks

On node-upf, verify the exact TAS image:

```bash
sudo docker pull moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
sudo docker image inspect \
  moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5 \
  --format 'IMAGE={{.RepoTags}} ID={{.Id}} CREATED={{.Created}} SIZE={{.Size}}'
```

The validated local image ID before publication was:

```text
sha256:a049f09c6f3bf974c2cc06a542bb975a13c249307deda1755b2f346a22c5744f
```

The Docker Hub push reported:

```text
2.4.4-tas-slice-metrics-mlx5:
digest: sha256:a049f09c6f3bf974c2cc06a542bb975a13c249307deda1755b2f346a22c5744f
```

---

## 16. What is source code and what is a binary artifact

The repository contains the custom scheduler implementation:

```text
upf/bess-custom/core/modules/tas_queue.cc
upf/bess-custom/core/modules/tas_queue.h
upf/bess-custom/core/modules/qos.cc
upf/bess-custom/core/modules/qos.h
upf/bess-custom/protobuf/module_msg.proto
```

It also stores the runtime pipeline and protobuf Python file:

```text
upf/image-tas/up4.bess
upf/image-tas/module_msg_pb2.py
```

The compiled `bessd` is intentionally excluded from Git because it was approximately 102 MB. It is preserved inside the published Docker image.

The current packaging Dockerfile is:

```dockerfile
FROM moreirar/upf-bess:2.4.4-slice-metrics-mlx5

COPY bessd /bin/bessd
COPY module_msg_pb2.py /opt/bess/pybess/builtin_pb/module_msg_pb2.py
COPY up4.bess /opt/bess/bessctl/conf/up4.bess

RUN chmod 755 /bin/bessd
```

This is sufficient to document how the validated runtime image was assembled, but not yet sufficient by itself to regenerate `bessd` from source.

---

## 17. Pinned upstream components

The current experiment knowledge base records the custom BESS development against OMEC BESS commit:

```text
ca50cc59642b4af6a92d79804a9cfb4af69784e6
```

The UPF setup script pins the auxiliary OMEC UPF checkout used for route control to:

```text
561ce402454e715ceebf426c5e91074d0859606a
```

TRex recovery uses release:

```text
v3.08
```

Pinning exact components matters when comparing experiment runs over time.

---

## 18. Recovery order summary

For a completely fresh pair of machines, the shortest safe sequence is:

### node-upf

```bash
cd ~
git clone --branch tas-upf-rebuild --single-branch \
  https://github.com/romoreira/Agentic-B5G-QoS-TSN.git
cd Agentic-B5G-QoS-TSN
# Replace fabric-topology.env with the topology generated for the NEW FABRIC slice.
chmod +x prepare-upf.sh upf/setup-upf.sh upf/configure-tas.sh
./prepare-upf.sh
```

### node-ue

```bash
cd ~
git clone --branch tas-upf-rebuild --single-branch \
  https://github.com/romoreira/Agentic-B5G-QoS-TSN.git
cd Agentic-B5G-QoS-TSN
# Replace fabric-topology.env with the same NEW FABRIC topology definition.
chmod +x prepare-ue.sh setup-ue-trex-loopback.sh setup-trex-v3.08.sh
./prepare-ue.sh
./setup-trex-v3.08.sh
```

### node-ue, TRex server terminal

```bash
cd /opt/trex-current
sudo ./t-rex-64 -i --stl --no-ofed-check
```

### node-ue, TRex console terminal

```bash
cd /opt/trex-current
./trex-console
```

Then:

```text
clear
start -p 0 -f /home/ubuntu/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab/trex_tas.py -t --session all --pps 100 --total 100
```

### node-upf, inspect TAS

```bash
sudo docker exec bess /opt/bess/bessctl/bessctl \
  command module tasQueue get_status EmptyArg
```

---

## 19. Failure checklist

### `fabric-topology.env not found`

Pass it explicitly:

```bash
export FABRIC_TOPOLOGY_CONFIG="$HOME/Agentic-B5G-QoS-TSN/fabric-topology.env"
```

### Interface MAC mismatch

The topology belongs to an old FABRIC VM. Regenerate `fabric-topology.env` for the new slice.

### BESS does not start

Check:

```bash
sudo docker logs bess --tail 200
ls -l /dev/infiniband
ibv_devinfo
cat /proc/meminfo | grep -i huge
```

### PFCP does not associate

From node-ue:

```bash
ping -c 2 -I <UE_CTRL_IFACE> 10.30.30.1
sudo docker logs pfcpsim --tail 200
```

On node-upf:

```bash
sudo docker logs pfcpiface --tail 200
```

### `unknown_class_drops` increases

First check the session QER:

```bash
sudo docker logs pfcpiface 2>&1 | grep 'session QER found' | tail
```

Expected QER ID is 0. If an application QER such as 2, 12, or 22 is selected, recreate the sessions using `prepare-ue.sh` so application MBR is one kbps below session MBR.

### TasQueue sees QFI 0

Confirm that `appQERLookup` and TasQueue use the same one-byte `qfi` metadata attribute. The validated runtime used the same metadata offset for the writer and reader.

### TRex starts with an OFED compatibility complaint

The validated server command uses:

```text
--no-ofed-check
```

### TRex reports two ports but no returned data

Check, in this order:

1. PFCP sessions exist.
2. session QER ID is 0.
3. TasQueue `packets_seen` increases.
4. TasQueue `packets_released` increases.
5. UPF route control installed the RETURN destination MAC route.
6. `/etc/trex_cfg.yaml` uses N3 as port 0 and RETURN as port 1.
7. New FABRIC MAC addresses match the topology file.

---

## 20. Recovery completeness assessment

### Already recoverable

- UE network configuration.
- PFCP/pfcpsim environment.
- Three logical QFI classes.
- Correct QER/MBR workaround.
- TRex v3.08 installation and two-port configuration.
- OMEC UPF bootstrap.
- MLX5/RDMA and hugepage preparation.
- Published BESS TAS image.
- Published PFCP and pfcpsim image references.
- TasQueue runtime schedule.
- TAS/PASSTHROUGH/STRICT/QUEUE_DRAIN mode control.
- QFI 1/2/3 traffic profile.
- TasQueue status and reset commands.
- RETURN capture helpers.
- Custom BESS/TasQueue source snapshot.

### Still desirable for archival-grade reproducibility

The remaining improvement is a **source-only container builder** that starts from the pinned OMEC BESS commit, overlays `upf/bess-custom/`, compiles `bessd`, generates the Python protobuf module, and then creates the runtime image without depending on an already published custom BESS image. This is not required to recover dead machines today because the validated runtime image is already on Docker Hub, but it is the next step if the goal is independence from Docker Hub as well.

---

## 21. Current validated checkpoint

Before this recovery documentation was created, the implementation had already demonstrated a real TAS forwarding run for QFI 1:

```text
mode: TAS_MODE_TAS
active_classes: 3
packets_seen: 100
packets_enqueued: 100
packets_released: 100

class_id: 1
qfi: 1
enqueued: 100
released: 100
peak_occupancy: 1
hold_ns_sum: 18177975
hold_ns_max: 664079
```

This is the functional checkpoint that a recovered deployment should reproduce before beginning higher-load, sensitivity, or scalability experiments.

The next clean experiment is the simultaneous QFI 1 + QFI 2 + QFI 3 test with cleared TRex and TasQueue counters.
