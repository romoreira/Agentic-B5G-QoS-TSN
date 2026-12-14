# 🧪 Testbed: two FABRIC VMs, PTP, UPF and TRex

```
            ┌──────────── node-ue ────────────┐            ┌──────── node-upf ────────┐
 TRex TX ── │ enp7s0np0  N3      10.10.10.2   │ ──GTP-U──▶ │ N3       10.10.10.1      │
            │                                 │            │  BESS UPF + TasQueue     │
 tcpdump ◀─ │ enp8s0np0  RETURN  10.20.20.2   │ ◀──N6───── │ N6       10.20.20.1      │
 pfcpsim ── │ enp9s0     CTRL    10.30.30.2   │ ───PFCP──▶ │ CTRL     10.30.30.1      │
            └─────────────────────────────────┘            └──────────────────────────┘
```

| Item | Value |
|---|---|
| VMs | 2 × Ubuntu 22.04, 8 vCPU, 16 GB RAM, 80 GB disk, same FABRIC site |
| Data NIC | NVIDIA ConnectX-6 (2 ports per VM: N3, N6/RETURN) |
| Control NIC | `NIC_Basic` (PFCP and SSH between nodes) |
| Clock | `CLOCK_REALTIME` on both VMs disciplined by `phc2sys` from the KVM virtual PTP clock |
| Gate | 1 BESS worker, burst 32, slot 1 µs, 4096 packets per class queue |

> ⚠️ Interface names, PCI addresses and MACs change with every allocation. Always use the
> `fabric-topology.env` exported for the **current** slice. It is ignored by Git.

---

## 1. Reserve the FABRIC slice

🖥️ **FABRIC Jupyter** (FABlib configured):

```bash
python fabric/create_ptp_slice.py create --name tas-upf-ptp --site CERN \
  --upf-host <site-worker-A> --ue-host <site-worker-B>
# wait for StableOK
python fabric/create_ptp_slice.py export --name tas-upf-ptp --upload
```

`export` writes `~/fabric-topology.env` on both VMs (format: [`fabric/fabric-topology.env.example`](../fabric/fabric-topology.env.example)).
On **both** VMs:

```bash
git clone https://github.com/romoreira/Agentic-B5G-QoS-TSN.git
cp ~/fabric-topology.env ~/Agentic-B5G-QoS-TSN/
```

## 2. Synchronize the clocks

🖥️ **both VMs**

```bash
sudo apt-get update && sudo apt-get install -y linuxptp "linux-modules-extra-$(uname -r)"
sudo modprobe ptp_kvm
for p in /sys/class/ptp/ptp*; do echo "/dev/${p##*/} $(cat $p/clock_name)"; done   # find "KVM virtual PTP"
sudo systemctl stop systemd-timesyncd
sudo systemd-run --unit=tas-phc2sys --property=Restart=on-failure \
  "$(command -v phc2sys)" -s /dev/ptpK -c CLOCK_REALTIME -O 0 -R 1 -m     # /dev/ptpK = KVM clock
sudo journalctl -u tas-phc2sys -n 5 --no-pager                            # offsets in ns, state s2
```

🖥️ **node-ue only**: discipline the RETURN NIC clock from `CLOCK_REALTIME`, so hardware RX timestamps share the time base:

```bash
ethtool -T enp8s0np0 | grep 'PTP Hardware Clock'                          # e.g. 1 -> /dev/ptp1
sudo systemd-run --unit=tas-phc2sys-return --property=Restart=on-failure \
  "$(command -v phc2sys)" -s CLOCK_REALTIME -c /dev/ptpR -O 0 -R 1 -m     # /dev/ptpR = RETURN PHC
```

The cycle origin is the PTP time modulo T on every host; no per-run offset is fitted.

## 3. Start the UPF

🖥️ **node-upf**

```bash
cd ~/Agentic-B5G-QoS-TSN
bash upf/deploy-profile.sh tas          # TasQueue image, 1 Gb/s slice meter
sudo docker exec bess bessctl show module tasQueue
```

| Profile | Image | Slice meter |
|---|---|---|
| `tas` | `upf-bess:…-v3-trace-mlx5` | 1 Gb/s |
| `tas-nopol` | `upf-bess:…-v3-trace-mlx5` | 100 Gb/s (capacity tests) |
| `stock` | `upf-bess:2.4.4-slice-metrics-mlx5` (no TasQueue) | 1 Gb/s |

The first deployment installs MLNX OFED, hugepages and Docker. Mode and schedule:

```bash
bash upf/configure-tas.sh tas            # or passthrough | drain | strict
```

## 4. Create the PFCP sessions

🖥️ **node-ue**

```bash
cd ~/Agentic-B5G-QoS-TSN
bash prepare-ue.sh                       # pfcpsim + 3 sessions (QFI 1, 2, 3)
pfcpsim-trex-lab/status-slices.sh
```

| QFI | UL TEID | UE address | Window (T = 1 ms) |
|---:|---:|---|---|
| 1 | 1 | 17.0.1.1 | [0, 333) µs |
| 2 | 11 | 17.0.2.1 | [333, 666) µs |
| 3 | 21 | 17.0.3.1 | [666, 1000) µs |

Recreate the sessions after every UPF restart: `pfcpsim-trex-lab/stop-slices.sh all && pfcpsim-trex-lab/start-slices.sh all`.

## 5. Install TRex

🖥️ **node-ue**

```bash
cd ~/Agentic-B5G-QoS-TSN
bash setup-trex-v3.08.sh                 # /opt/trex-current, /etc/trex_cfg.yaml, /etc/trex_cfg-n3-dummy.yaml
```

**rdma-core v55** (TRex v3.08 needs `MLX5_1.24`, absent from the Ubuntu 22.04 library):

```bash
sudo apt-get install -y build-essential cmake gcc libudev-dev libnl-3-dev libnl-route-3-dev \
  ninja-build pkg-config python3-dev cython3 python3-docutils pandoc
git clone --depth 1 --branch v55.0 https://github.com/linux-rdma/rdma-core.git ~/rdma-core-v55.0
(cd ~/rdma-core-v55.0 && bash build.sh)
```

**TRex with realtime capture timestamps** (transmit records on `CLOCK_REALTIME`):

```bash
git clone https://github.com/cisco-system-traffic-generator/trex-core.git ~/trex-ptp-source
git -C ~/trex-ptp-source switch --detach e2777369716b9a8872ada0d1ddeab6e8164d19ce
git -C ~/trex-ptp-source apply ~/Agentic-B5G-QoS-TSN/fabric/trex-realtime-capture.patch
(cd ~/trex-ptp-source/linux_dpdk && ./b configure && ./b build)
```

The campaign runner starts this server itself (`--cfg /etc/trex_cfg-n3-dummy.yaml --no-watchdog`).
For a manual smoke test with the packaged server:

```bash
cd /opt/trex-current && lib=~/rdma-core-v55.0/build/lib
sudo env LD_PRELOAD=$lib/libibverbs.so.1:$lib/libmlx5.so.1 LD_LIBRARY_PATH=$lib:$PWD/so/x86_64 \
  ./t-rex-64 -i --stl --no-ofed-check
# second terminal: ./trex-console
#   start -p 0 -f ~/Agentic-B5G-QoS-TSN/pfcpsim-trex-lab/trex_slice1.py -m 10pps -d 5
#   stats --port 0 1 -p
```

## 6. Allow the runner to control node-upf

🖥️ **node-ue**

```bash
ssh-keygen -t ed25519 -N '' -f ~/.ssh/tas_upf_campaign
ssh-copy-id -i ~/.ssh/tas_upf_campaign.pub ubuntu@10.30.30.1
ssh -i ~/.ssh/tas_upf_campaign -o BatchMode=yes ubuntu@10.30.30.1 true && echo OK
```

Both nodes must be on the same commit. Next: [run the campaigns](campaigns.md).

---

## 🩺 Checks

| Symptom | Check |
|---|---|
| `fabric-topology.env not found` | copy the exported file to the repository root or set `FABRIC_TOPOLOGY_CONFIG` |
| BESS does not start | `sudo docker logs bess --tail 200` · `ibv_devinfo` · `grep -i huge /proc/meminfo` |
| PFCP does not associate | `ping -I enp9s0 10.30.30.1` · `sudo docker logs pfcpsim` / `pfcpiface` |
| `unknown_class_drops` grows | session QER must be ID 0: re-run `prepare-ue.sh` (application MBR = session MBR − 1 kbps) |
| TX without RX | sessions exist → TasQueue `packets_seen`/`packets_released` grow → MACs match the topology |
| TasQueue state | `sudo docker exec bess bessctl command module tasQueue get_status EmptyArg` |
| Clock | `journalctl -u tas-phc2sys -u tas-phc2sys-return -n 5` (restart both after a reboot) |
