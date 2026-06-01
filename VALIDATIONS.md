# SliceTAS Validation Log

## Purpose

This document records the validation path used to evolve the BESS UPF datapath from a working baseline to a KeepON inspired logical calendar ring inside the UPF egress path.

The goal is practical reproducibility. It captures the build decisions, patch intent, commands, counters, interpretation, and next experimental bases.

This is not the final experiment protocol. It is the engineering validation trail up to the point where the datapath worked with three temporal classes and one best effort class.

## Final validated state

```text
BESS image
upf-bess:slicetas

BESS build image
bess_build:slicetas

Runtime BESS config
/home/ubuntu/bess-upf/config/upf-dpdk-local-slicetas.jsonc

UPF pipeline inside image
/opt/bess/bessctl/conf/up4.bess

Main source locations
~/tsn/bess/plugins/slice_tas
~/tsn/upf/conf/up4.bess
~/tsn/upf/Dockerfile
```

The final validated scheduler model is

```text
Class 1
inner UDP source port 10001
temporal window 0 us to 200 us

Class 2
inner UDP source port 10011
temporal window 200 us to 450 us

Class 3
inner UDP source port 10021
temporal window 450 us to 700 us

Class 4
inner UDP source port 10031
best effort, outside configured temporal flows
```

Final validated counters

```text
seen        1506501
fwd         1506501
enq         1506501
deq         1506501
drop        0

src10001    442481
src10011    442481
src10021    400298
src10031    221241
src_other   0
src_missing 0

crit_enq    1285260
be_enq      221241
crit_deq    1285260
be_deq      221241

rel         1285260
crit_wait   75928679
crit_escape 0
be_in_crit  0

crit_drop   0
be_drop     0

max_crit_q  155
max_be_q    55
```

Interpretation

```text
The three temporal classes were mapped to the calendar ring.
The fourth class was mapped to best effort.
No temporal class escaped outside the temporal release path.
Best effort did not transmit inside temporal windows.
No internal SliceTAS drop was observed.
The UPF datapath remained functional.
```

## What was built

A BESS plugin called `SliceTAS` was inserted into the BESS UPF uplink egress path after `executeFAR` and before the N6 route lookup.

Effective pipeline section

```text
executeFAR
SliceTAS
enp8s0np0Routes
N6
```

The plugin is KeepON inspired in this sense

```text
KeepON controls transmission according to a cyclic time structure close to the NIC transmit path.

SliceTAS controls UPF egress release according to a logical calendar ring inside BESS.
```

It is not a direct NIC TX ring implementation. It is a logical calendar ring inside the UPF datapath.

## What was not claimed

The current validation does not yet prove one way latency improvement, deadline satisfaction, or receiver side jitter reduction. It proves datapath integration, queue ownership, timed release behavior, class separation, and absence of internal drops under the basic traffic test.

Receiver side experiments remain the next step.

## Testbed runtime context

Working runtime containers on the UPF host

```text
bess
upf-bess:slicetas

bess-routectl
upf-bess:slicetas

pfcpiface
upf-pfcp:2.4.2-dev
```

Important BESS runtime traits

```text
network mode
host

privileged
true

config mount
/home/ubuntu/bess-upf/config/upf-dpdk-local-slicetas.jsonc -> /opt/bess/bessctl/conf/upf.jsonc
```

The route control container was recreated with PID namespace attached to the current `bess` container.

```bash
sudo docker run -d \
  --name bess-routectl \
  --network host \
  --pid container:bess \
  -v /home/ubuntu/bess-upf/upf/conf/route_control.py:/route_control.py \
  --entrypoint python3 \
  upf-bess:slicetas \
  /route_control.py -i enp7s0np0 enp8s0np0
```

PFCP sessions were recreated from the TRex host.

```bash
cd ~/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit
./setup_pfcpsim.sh
```

The basic traffic check was run from the TRex host.

```bash
cd ~/tsn/test-upf

export TREX_HOME=/opt/trex/v3.08
export TOOLKIT=$HOME/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit
export PYTHONPATH=$TREX_HOME/automation/trex_control_plane/interactive:$TOOLKIT/scripts:$PYTHONPATH

python3 check_basic_tx_rx.py
```

## DPDK and Mellanox runtime fix

The custom runtime initially failed because `libmlx5.so.1` was not present in the new image and the mlx5 PMDs were not linked into `/opt/bess/lib/dpdk-pmds`.

The Dockerfile was adjusted to install the mlx5 runtime library and include the mlx5 DPDK PMDs.

Runtime validation command

```bash
sudo docker run --rm \
  --entrypoint /bin/bash \
  upf-bess:slicetas \
  -lc '
find /usr /usr/local /opt -name "libmlx5.so*" -o -name "libibverbs.so*" 2>/dev/null | sort
find /opt/bess/lib/dpdk-pmds -iname "*mlx5*" -print | sort
ldd /usr/local/lib/x86_64-linux-gnu/librte_net_mlx5.so | grep -E "mlx5|ibverbs|not found" || true
'
```

Expected result

```text
libmlx5.so.1 found
libibverbs.so.1 found
no not found line in ldd
```

## Build commands

Build BESS plugin image from `~/tsn/bess`.

```bash
cd ~/tsn/bess

rm -rf core/pb core/.deps
find core -name "*.o" -delete
find core -name "*.d" -delete
mkdir -p core/pb
touch core/pb/.gitkeep

sudo docker build \
  --no-cache \
  --network=host \
  --progress=plain \
  -f env/Dockerfile \
  -t bess_build:slicetas \
  .
```

Build UPF BESS runtime from `~/tsn/upf`.

```bash
cd ~/tsn/upf

sudo docker build \
  --no-cache \
  --network=host \
  --progress=plain \
  --target bess \
  -t upf-bess:slicetas \
  .
```

Validate final image content.

```bash
sudo docker run --rm \
  --entrypoint /bin/bash \
  upf-bess:slicetas \
  -lc '
grep -nA8 "sliceTAS::SliceTAS" /opt/bess/bessctl/conf/up4.bess
strings /bin/modules/slice_tas.so | grep -E "flow_src_port|src10001|src10011|src10021|src10031" || true
ldd /usr/local/lib/x86_64-linux-gnu/librte_net_mlx5.so | grep -E "mlx5|ibverbs|not found" || true
'
```

## Phase 1 validation

Intent

```text
Validate that SliceTAS compiles, loads, enters the real UPF datapath, and forwards traffic in passthrough mode without breaking PFCP, QER, FAR, routing, or forwarding.
```

Behavior

```text
ProcessBatch forwards directly.
No queueing.
No gate.
No temporal behavior.
```

Expected counters

```text
seen > 0
fwd  > 0
enq  = 0
deq  = 0
drop = 0
```

Observed result

```text
seen=1506511
fwd=1506511
enq=0
deq=0
drop=0
```

Interpretation

```text
Phase 1 validated reachability and compatibility only.
It did not validate time aware behavior.
```

## Phase 2 validation

Intent

```text
Validate that SliceTAS can own an internal queue and forward packets through RunTask.
```

Behavior

```text
ProcessBatch enqueues.
RunTask drains.
No time gate yet.
```

Observed result

```text
seen=3013019
fwd=3013019
enq=3013019
deq=3013019
drop=0
```

Interpretation

```text
Phase 2 validated queue ownership and task based forwarding inside BESS.
```

## Phase 3 validation with one temporal class

Intent

```text
Introduce a logical calendar ring and validate that packets can be held while the window is closed and released when the window opens.
```

Ring settings

```text
hyperperiod_ns = 1000000
slot_ns        = 10000
window_ns      = 500000
offset_ns      = 0
queue_size     = 65536
passthrough    = false
```

Observed result

```text
seen        1506513
fwd         1506513
enq         1506513
deq         1506513
drop        0

crit_enq    1506513
be_enq      0
crit_deq    1506513
be_deq      0

rel         1506513
crit_wait   17973191
crit_escape 0
be_in_crit  0
crit_drop   0
be_drop     0
max_crit_q  446
max_be_q    0
```

Interpretation

```text
This proved that packets accumulated while the window was closed and were later released when the window opened.
```

## Phase 3.1 diagnostic by inner UDP source port

Why it was needed

```text
The traffic initially arrived with QFI 0.
To separate four classes, SliceTAS was extended to read the inner UDP source port.
```

The TRex traffic already generated four distinguishable streams

```text
Class 1
TEID 1
UE IP 10.250.0.1
UDP source port 10001
PG ID 1

Class 2
TEID 11
UE IP 10.250.0.2
UDP source port 10011
PG ID 11

Class 3
TEID 21
UE IP 10.250.0.3
UDP source port 10021
PG ID 21

Class 4
TEID 31
UE IP 10.250.0.4
UDP source port 10031
PG ID 31
```

TRex packet shape

```python
Ether()
/ IP(src=GNB_IP, dst=UPF_N3_IP)
/ UDP(sport=2152, dport=2152, chksum=0)
/ GTP_U_Header(teid=SLICE_TEIDS[idx])
/ IP(src=SLICE_UE_IPS[idx], dst=DN_IP)
/ UDP(sport=SLICE_SRC_PORTS[idx], dport=5555, chksum=0)
/ ("X" * PAYLOAD_BYTES)
```

SliceTAS metadata addition

```cpp
src_port_attr_id_ = AddMetadataAttr("src_port", 2, Attribute::AccessMode::kRead);
```

Diagnostic counters

```text
src10001
src10011
src10021
src10031
src_other
src_missing
last_src
last_src_swap
```

Observed result

```text
src10001=442481
src10011=442481
src10021=400471
src10031=221241
src_other=0
src_missing=0
```

Interpretation

```text
SliceTAS correctly observed the four TRex internal UDP source ports.
```

## Phase 3.2 validation with three temporal classes and one best effort class

Intent

```text
Validate three temporal classes plus one best effort class.
```

Final `up4.bess` SliceTAS block

```python
sliceTAS::SliceTAS(flows=[
    {'qfi':0,'src_port':10001,'period_ns':1000000,'deadline_ns':250000,'window_ns':200000,'offset_ns':0},
    {'qfi':0,'src_port':10011,'period_ns':1000000,'deadline_ns':500000,'window_ns':250000,'offset_ns':200000},
    {'qfi':0,'src_port':10021,'period_ns':1000000,'deadline_ns':750000,'window_ns':250000,'offset_ns':450000}
], hyperperiod_ns=1000000, slot_ns=10000, queue_size=65536, dummy_mode='logical', clock_mode='tsc', passthrough=False)
```

Class 4, source port `10031`, was intentionally left out of `flows`, so it was mapped to best effort.

Window plan

```text
0 us to 200 us
Class 1
src_port 10001

200 us to 450 us
Class 2
src_port 10011

450 us to 700 us
Class 3
src_port 10021

700 us to 1000 us
Class 4
best effort
src_port 10031
```

Observed result

```text
seen=1506501
fwd=1506501
enq=1506501
deq=1506501
drop=0

crit_enq=1285260
be_enq=221241
crit_deq=1285260
be_deq=221241

rel=1285260
crit_wait=75928679
crit_escape=0
be_in_crit=0

crit_drop=0
be_drop=0
max_crit_q=155
max_be_q=55

src10001=442481
src10011=442481
src10021=400298
src10031=221241
src_other=0
src_missing=0
```

Consistency check

```text
src10001 + src10011 + src10021 = crit_enq
442481 + 442481 + 400298 = 1285260

src10031 = be_enq
221241 = 221241
```

Interpretation

```text
The classification and ring behavior matched the design.
Three temporal classes entered critical queues.
The fourth class entered best effort.
Critical classes were released through temporal windows.
Best effort was drained separately.
There were no SliceTAS drops.
There was no critical escape.
There was no best effort release inside critical windows.
```

## Source level patch summary

Protobuf additions

```protobuf
uint32 src_port = 6;
bool passthrough = 8;
```

Header additions

```cpp
int qfi_attr_id_;
int src_port_attr_id_;

uint32_t flow_qfi_[kMaxCriticalFlows];
uint32_t flow_src_port_[kMaxCriticalFlows];
struct llring *flow_q_[kMaxCriticalFlows];
struct llring *be_queue_;
```

Metadata reads

```cpp
qfi_attr_id_ = AddMetadataAttr("qfi", 1, Attribute::AccessMode::kRead);
src_port_attr_id_ = AddMetadataAttr("src_port", 2, Attribute::AccessMode::kRead);
```

Per flow classifier storage

```cpp
flow_qfi_[i] = arg.flows(i).qfi();
flow_src_port_[i] = arg.flows(i).src_port();
```

Preferred classifier

```cpp
if (flow_src_port_[f] != 0 &&
    (src_port == flow_src_port_[f] ||
     src_port_swapped == flow_src_port_[f])) {
  dst = flow_q_[f];
  critical_match = true;
  break;
}
```

QFI fallback

```cpp
if (!critical_match) {
  for (size_t f = 0; f < n_flows_; f++) {
    if (flow_src_port_[f] == 0 && flow_qfi_[f] == qfi) {
      dst = flow_q_[f];
      critical_match = true;
      break;
    }
  }
}
```

Calendar ring position

```cpp
const uint64_t hp = hyperperiod_ns_ ? hyperperiod_ns_ : 1000000;
const uint64_t pos = now_ns % hp;
const uint64_t slot = slot_ns_ ? (pos / slot_ns_) : 0;
stats_.current_slot = slot;
```

Flow window check

```cpp
const uint64_t off = flow.offset_ns() % hp;
const uint64_t rel = (pos + hp - off) % hp;
return rel < win;
```

## Operational sequence after changing the image

Restart BESS

```bash
TS=$(date +%Y%m%d-%H%M%S)

sudo docker commit bess bess:before-slicetas-change-$TS

sudo docker rm -f bess-routectl 2>/dev/null || true
sudo docker rm -f bess 2>/dev/null || true

sudo docker run -d \
  --name bess \
  --network host \
  --privileged \
  -v /sys/devices/system/node:/sys/devices/system/node \
  -v /lib/modules:/lib/modules \
  -v /dev/hugepages:/dev/hugepages \
  -v /dev/infiniband:/dev/infiniband \
  -v /home/ubuntu/bess-upf/config/upf-dpdk-local-slicetas.jsonc:/opt/bess/bessctl/conf/upf.jsonc \
  -v /sys:/sys \
  upf-bess:slicetas \
  -grpc-url=0.0.0.0:10514

sleep 3
sudo docker logs --tail 60 bess
```

Load pipeline

```bash
sudo docker exec bess bash -lc '
bessctl run file /opt/bess/bessctl/conf/up4.bess
bessctl show module sliceTAS
'
```

Route control

```bash
sudo docker run -d \
  --name bess-routectl \
  --network host \
  --pid container:bess \
  -v /home/ubuntu/bess-upf/upf/conf/route_control.py:/route_control.py \
  --entrypoint python3 \
  upf-bess:slicetas \
  /route_control.py -i enp7s0np0 enp8s0np0
```

PFCP

```bash
sudo docker restart pfcpiface
sleep 3
sudo docker logs --tail 40 pfcpiface
```

PFCP sessions from TRex

```bash
cd ~/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit
./setup_pfcpsim.sh
```

Run traffic from TRex

```bash
cd ~/tsn/test-upf

export TREX_HOME=/opt/trex/v3.08
export TOOLKIT=$HOME/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit
export PYTHONPATH=$TREX_HOME/automation/trex_control_plane/interactive:$TOOLKIT/scripts:$PYTHONPATH

python3 check_basic_tx_rx.py
```

Inspect counters from UPF

```bash
sudo docker exec bess bash -lc '
echo "--- sliceTAS after traffic ---"
bessctl show module sliceTAS

echo "--- drops ---"
for m in appQERMeterRed sessionQERMeterRed appQERStatusDrop sessionQERStatusDrop pdrLookupFail farLookupFail; do
  echo "--- $m ---"
  bessctl show module $m 2>/dev/null || true
done
'
```

## Suggested commit commands

Review every diff before committing.

```bash
cd ~/tsn/bess
git status
git diff -- plugins/slice_tas/protobuf/slice_tas_msg.proto plugins/slice_tas/modules/slice_tas.h plugins/slice_tas/modules/slice_tas.cc env/Dockerfile

cd ~/tsn/upf
git status
git diff -- Dockerfile conf/up4.bess conf/upf.jsonc
```

Suggested commits

```bash
cd ~/tsn/bess
git add plugins/slice_tas/protobuf/slice_tas_msg.proto \
        plugins/slice_tas/modules/slice_tas.h \
        plugins/slice_tas/modules/slice_tas.cc \
        env/Dockerfile
git commit -m "Add SliceTAS calendar ring validation support"

cd ~/tsn/upf
git add Dockerfile conf/up4.bess conf/upf.jsonc
git commit -m "Integrate SliceTAS into BESS UPF pipeline"
```

If the repository to preserve is `~/Agentic-B5G-QoS-TSN`, copy the final plugin and image patches back there before committing.

```bash
cp -a ~/tsn/bess/plugins/slice_tas ~/Agentic-B5G-QoS-TSN/plugin/slice_tas

mkdir -p ~/Agentic-B5G-QoS-TSN/upf_patches/final_phase32
cp ~/tsn/upf/conf/up4.bess ~/Agentic-B5G-QoS-TSN/upf_patches/final_phase32/up4.bess
cp ~/tsn/upf/Dockerfile ~/Agentic-B5G-QoS-TSN/upf_patches/final_phase32/Dockerfile

cd ~/Agentic-B5G-QoS-TSN
git status
git add plugin/slice_tas upf_patches/final_phase32
git commit -m "Document and preserve SliceTAS Phase 3.2 validation"
```

## Recommended next experiment bases

Use these bases

```text
Base 1
UPF original, no SliceTAS

Base 2
SliceTAS Phase 1, passthrough

Base 3
SliceTAS Phase 2, internal FIFO queue without time gates

Method
SliceTAS Phase 3.2, calendar ring with three temporal classes and one best effort class
```

Do not use a QER only baseline for this validation path if the goal is to isolate calendar ring behavior rather than rate limiting.

## Recommended next measurements

Start with receiver side packet timing on N6 classified by UDP source port.

Measure per class

```text
received packets
loss
inter arrival mean
inter arrival standard deviation
inter arrival p95
inter arrival p99
burst size
burst duration
packets per 1 ms hyperperiod
window conformance
```

For absolute one way latency, add a sequence number and transmit timestamp inside the inner UDP payload. PGID is not enough because UPF decapsulation changes the observed packet shape and TRex PGID RX counters do not match after the UPF.

A robust payload layout can be

```text
magic
class id
sequence id
tx timestamp ns
padding
```

Then the N6 receiver can compute

```text
rx_time_ns - tx_timestamp_ns
```

Start with inter arrival and jitter first.

