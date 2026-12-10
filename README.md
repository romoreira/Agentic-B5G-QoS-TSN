# Software Time-Aware Scheduling at the UPF Egress for Time-Sensitive Mobile Services

**TAS-UPF · FABRIC testbed · OMEC BESS-UPF · PFCP · Cisco TRex**

This repository restores a two-node, three-QFI TAS-UPF experiment. The UPF decapsulates GTP-U, classifies traffic using PFCP-installed QERs and schedules N6 egress. A TRex instance on the other node generates N3 traffic and receives the returned packets. Both VMs discipline their system clocks from FABRIC's KVM virtual PTP clock. The receiver capture can record absolute `CLOCK_REALTIME` timestamps for packet-level phase analysis.

> This is a software UPF egress scheduler and a receiver-side timing experiment. The capture timestamps are taken in TRex's RX software path, after polling the NIC; they are not NIC hardware ingress timestamps. See [Timing and measurement](#-timing-and-measurement).

## 🧭 Setup at a glance

| Host | Data interfaces | Control interface | Main services |
| --- | --- | --- | --- |
| `node-upf` | ConnectX-6 N3 and N6/RETURN | PFCP on `ctrl` | BESS, `pfcpiface`, route control, TAS |
| `node-ue` | ConnectX-6 N3 and RETURN | PFCP on `ctrl` | `pfcpsim`, TRex TX/RX |

| Network | UPF | UE | Purpose |
| --- | --- | --- | --- |
| N3 | `10.10.10.1/24` | `10.10.10.2/24` | GTP-U traffic |
| N6/RETURN | `10.20.20.1/24` | `10.20.20.2/24` | Decapsulated traffic and receiver capture |
| CTRL | `10.30.30.1/24` | `10.30.30.2/24` | PFCP, outside the BESS data ports |

The N6 output returns to the UE node; this topology has no separate MEC node. `enp3s0` is FABRIC management and must never be assigned to BESS or TRex. Interface names and MAC addresses are allocation-specific. The topology file generated for the **current** slice is required on both VMs.

Clone the documentation branch in FABRIC Jupyter and, after the reservation is stable, on both VMs:

```bash
git clone --branch docs/ptp-reproducibility \
  https://github.com/romoreira/Agentic-B5G-QoS-TSN.git
cd Agentic-B5G-QoS-TSN
```

These commands apply after this branch has been published. On an existing checkout, use `git fetch origin` and `git switch docs/ptp-reproducibility` instead of cloning again.

## 📦 Pinned runtime artifacts

| Component | Image |
| --- | --- |
| BESS with realtime TAS clock and matching enqueue timestamps | `moreirar/upf-bess:2.4.4-tas-ptp-realtime-v2-mlx5` |
| BESS immutable reference | `moreirar/upf-bess@sha256:f73751487b324a3304c895e211dcd6a2609c059ee0843187995598daaf73fbbe` |
| PFCP agent | `moreirar/upf-pfcp:2.4.4-tas-slice-metrics` |
| PFCP simulator | `moreirar/pfcpsim:patched` |

The BESS digest above is the image tested in the CERN pilot and pushed to Docker Hub. The setup scripts still default to an older BESS tag; **pass `MLX5_BESS_IMAGE` explicitly** as shown below. `upf/image-tas/Dockerfile` packages a compiled `bessd` and is not, by itself, a source-only builder. The modified scheduler source is in `upf/bess-custom/core/modules/tas_queue.cc`.

## 🧱 1. Reserve FABRIC nodes

Use a PTP-capable FABRIC site with two hosts that can each supply a ConnectX-6 component. Run these commands **in FABRIC Jupyter**, where FABlib is configured:

```bash
python fabric/create_ptp_slice.py create \
  --name tas-upf-ptp-cern --site CERN \
  --upf-host cern-w4.fabric-testbed.net \
  --ue-host cern-w3.fabric-testbed.net
```

Host availability changes. Choose available hosts before submission. The script creates N3, N6/RETURN and CTRL in one reservation; it does not require the extra, later control-network cell from the original notebook. Wait for the slice to reach `StableOK`, then generate the current MAC/interface map and upload it to both VMs:

```bash
python fabric/create_ptp_slice.py export --name tas-upf-ptp-cern --upload
```

`export` fails safely if the slice is not yet stable or a FABRIC MAC does not match a Linux interface. Each VM receives `/home/ubuntu/fabric-topology.env`. **Do not commit this generated topology**; a replacement slice gets different MAC addresses. The original notebook's site inventory, abandoned CIEN reservation, repeated state checks and separate CTRL modification are not part of the recovery path.

## 🕒 2. Prepare the common time reference

Run on **both `node-upf` and `node-ue`**, before collecting timing measurements:

```bash
sudo apt-get update
sudo apt-get install -y linuxptp "linux-modules-extra-$(uname -r)"
sudo modprobe ptp_kvm
for p in /sys/class/ptp/ptp*; do
  [ -r "$p/clock_name" ] && printf '%s %s\n' "/dev/${p##*/}" "$(cat "$p/clock_name")"
done
```

Find the device labeled `KVM virtual PTP` in the output. On the validated CERN nodes it was `/dev/ptp2`; verify this **after every new allocation**. If it is `/dev/ptp2`, run on both nodes:

```bash
sudo systemctl stop systemd-timesyncd
systemctl is-active --quiet tas-phc2sys || \
  sudo systemd-run --unit=tas-phc2sys --property=Restart=on-failure \
    "$(command -v phc2sys)" -s /dev/ptp2 -c CLOCK_REALTIME -O 0 -R 1 -m
sudo journalctl -u tas-phc2sys -n 8 --no-pager
```

Look for `s2` offsets after convergence. The transient `systemd-run` service is not a permanent boot configuration: recheck and restart it after a VM reboot. Do not run a second process that adjusts `CLOCK_REALTIME` at the same time. FABRIC documents `ptp_kvm` as a VM interface to the host PTP/GPS time source and states that end-to-end accuracy within VMs is on the order of tens of microseconds. Both VMs have separately disciplined clocks; they do not expose one shared physical oscillator. For the timing campaign, record clock and inter-node offset logs throughout runs, and keep uncertainty away from window boundaries. See [FABRIC's PTP role](https://github.com/fabric-testbed/ptp).

## 🐳 3. Start the UPF

Run on **`node-upf`** after cloning this branch. The uploaded topology is outside the repository to prevent accidental reuse of stale MACs:

```bash
cd ~/Agentic-B5G-QoS-TSN
FABRIC_TOPOLOGY_CONFIG="$HOME/fabric-topology.env" \
MLX5_BESS_IMAGE='moreirar/upf-bess@sha256:f73751487b324a3304c895e211dcd6a2609c059ee0843187995598daaf73fbbe' \
  bash ./prepare-upf.sh
```

This installs the dependencies, configures ConnectX-6/hugepages, starts `bess`, `pfcpiface` and `bess-routectl`, and installs the QFI 1/2/3 TAS schedule (`1 ms` cycle; windows `[0,333)`, `[333,666)` and `[666,1000) µs`). It can reconfigure data-interface IPs; use the management connection (`enp3s0`) to administer the VM.

```bash
sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
sudo docker exec bess bessctl show module tasQueue
```

`bess`, `pfcpiface` and `bess-routectl` must be running. `tasQueue` should show `mode=tas` and three active classes. The PFCP sessions are created **after** the UPF starts.

## 📡 4. Create the UE/PFCP sessions

Run on **`node-ue`** with the same generated topology:

```bash
cd ~/Agentic-B5G-QoS-TSN
FABRIC_TOPOLOGY_CONFIG="$HOME/fabric-topology.env" bash ./prepare-ue.sh
```

`prepare-ue.sh` sets up `pfcpsim`, applies the application-QER MBR correction, removes its initial single-session smoke-test state, and creates three sessions:

| QFI | UL TEID | UE source address | TAS window in a 1 ms cycle |
| ---: | ---: | --- | --- |
| 1 | 1 | `17.0.1.1` | `[0,333) µs` |
| 2 | 11 | `17.0.2.1` | `[333,666) µs` |
| 3 | 21 | `17.0.3.1` | `[666,1000) µs` |

```bash
cd ~/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab
./status-slices.sh
```

If the UPF is restarted later, recreate the sessions **on `node-ue`**:

```bash
cd ~/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab
./stop-slices.sh all
./start-slices.sh all
```

## 🚦 5. Install TRex and verify forwarding

On **`node-ue`**, the repository installer downloads TRex v3.08 and writes `/etc/trex_cfg.yaml` from the current FABRIC NIC MACs and PCI addresses:

```bash
cd ~/Agentic-B5G-QoS-TSN
FABRIC_TOPOLOGY_CONFIG="$HOME/fabric-topology.env" bash ./setup-trex-v3.08.sh
```

The validated CERN nodes needed an `rdma-core` userspace library providing `MLX5_1.24` because the OS `libmlx5.so.1` did not satisfy TRex v3.08. The local build used `~/rdma-core-v55.0/build/lib`. Verify the library and its dependency before launching:

```bash
readelf -V "$HOME/rdma-core-v55.0/build/lib/libmlx5.so.1" | grep -w MLX5_1.24
```

If that file is absent on a fresh VM, build rdma-core v55.0 in-place first, as described by [rdma-core upstream](https://github.com/linux-rdma/rdma-core#building):

```bash
sudo apt-get install -y build-essential cmake gcc libudev-dev libnl-3-dev \
  libnl-route-3-dev ninja-build pkg-config python3-dev cython3 python3-docutils pandoc
git clone --depth 1 --branch v55.0 https://github.com/linux-rdma/rdma-core.git \
  "$HOME/rdma-core-v55.0"
cd "$HOME/rdma-core-v55.0"
bash build.sh
readelf -V build/lib/libmlx5.so.1 | grep -w MLX5_1.24
```

This library build is a **prerequisite** on the tested CERN VM image and is not installed by `setup-trex-v3.08.sh`. The [detailed recovery tutorial](TUTORIAL.md) records the older runtime and general troubleshooting, but its unqualified TRex launch command does not cover this CERN library mismatch.

For basic forwarding, launch the packaged server in one terminal:

```bash
cd /opt/trex-current
lib="$HOME/rdma-core-v55.0/build/lib"
sudo env LD_PRELOAD="$lib/libibverbs.so.1:$lib/libmlx5.so.1" \
  LD_LIBRARY_PATH="$lib:$PWD/so/x86_64" \
  ./t-rex-64 -i --stl --no-ofed-check
```

In a second terminal:

```bash
cd /opt/trex-current
./trex-console
```

In the `trex>` console, run a short forwarding check:

```text
start -p 0 -f /home/ubuntu/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab/trex_slice1.py -m 10pps -d 5
stats --port 0 1 -p
```

Port 0 is N3 TX; port 1 is N6/RETURN RX. Inspect the UPF counters if TX increases without RX:

```bash
sudo docker exec -i bess python3 - <<'PY'
import sys
sys.path.insert(0, "/opt/bess")
from pybess.bess import BESS
b = BESS()
b.connect()
print(b.run_module_command("tasQueue", "get_status", "EmptyArg", {}))
PY
```

## ⏱️ 6. Receiver capture for timing experiments

TRex's standard in-memory capture timestamps use a server monotonic time domain. For absolute receiver phase measurements, apply [`fabric/trex-realtime-capture.patch`](fabric/trex-realtime-capture.patch) to the pinned TRex v3.08 source and build a separate executable:

```bash
git clone https://github.com/cisco-system-traffic-generator/trex-core.git "$HOME/trex-ptp-source"
git -C "$HOME/trex-ptp-source" switch --detach e2777369716b9a8872ada0d1ddeab6e8164d19ce
git -C "$HOME/trex-ptp-source" apply \
  "$HOME/Agentic-B5G-QoS-TSN/fabric/trex-realtime-capture.patch"
cd "$HOME/trex-ptp-source/linux_dpdk"
./b configure
./b build
```

Stop the packaged TRex server before starting this compiled server. In the server terminal:

```bash
cd "$HOME/trex-ptp-source/scripts"
mkdir -p tmp
lib="$HOME/rdma-core-v55.0/build/lib"
sudo env LD_PRELOAD="$lib/libibverbs.so.1:$lib/libmlx5.so.1" \
  LD_LIBRARY_PATH="$lib:$PWD/so/x86_64" \
  ./t-rex-64 -i --stl --no-ofed-check --no-scapy-server
```

`--no-scapy-server` avoids the auxiliary daemon's attempt to read the private home directory as `nobody`. In a second terminal on **`node-ue`**, capture all three PFCP sessions; this profile reads the live topology MACs instead of its historical hard-coded defaults:

```bash
cd ~/Agentic-B5G-QoS-TSN
PYTHONPATH=/opt/trex-current/automation/trex_control_plane/interactive \
  python3 fabric/capture_3classes.py --name tas-pilot --pps 100 --total 100
ls -lh "$HOME/trex-ptp-source/scripts/tmp/tas-pilot.pcapng"
```

The server's `file:///tmp/...` endpoint maps to `tmp/` under the server's working directory. The PCAPNG stores TX and RX packets with absolute UTC timestamps, at microsecond file resolution. The modified capture reads `CLOCK_REALTIME` for each packet. On RX it is called near the start of the TRex RX processing path. A timestamp on the receiver CPU is later than the physical NIC ingress event; document this measurement point and its uncertainty.

The current commands are a **forwarding/timing pilot**, not the full experiment campaign. Record the exact schedule, image digest, PFCP sessions, clock logs, packet traces, offered load, losses and repeated runs when producing paper results. Classifying a packet near a window boundary without an uncertainty margin can overstate conformance.

## 🔁 Operating modes and recovery

On **`node-upf`**, select a mode with the same schedule and reset counters:

```bash
cd ~/Agentic-B5G-QoS-TSN
bash upf/configure-tas.sh strict
bash upf/configure-tas.sh tas
```

Run these as separate steps around captures; the final command restores TAS. `strict` is a useful timing control. A congestion comparison additionally requires a defined bottleneck and offered load. Recreate UE sessions after restarting the UPF, and check the two PTP services again after reboot.

## 📚 Source and recovery notes

- [Detailed recovery tutorial](TUTORIAL.md) documents the original setup, dependencies and failure checks; older image digests in that document refer to the earlier experimental baseline.
- [`upf/bess-custom/`](upf/bess-custom/) contains the modified BESS source. The published Docker image is the pinned recovery artifact.
- [`fabric/create_ptp_slice.py`](fabric/create_ptp_slice.py) replaces the exploratory FABRIC notebook cells with one creation/export path.
- [`fabric/capture_3classes.py`](fabric/capture_3classes.py) records a small three-class receiver pilot. The full campaign runner and analysis should be versioned separately with their run manifests and raw traces.
