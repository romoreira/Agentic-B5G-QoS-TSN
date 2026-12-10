# TAS-UPF Experiment Knowledge Base
**Checkpoint:** August 18, 2026  |  **Language:** en-US  |  **Purpose:** reproducible implementation and experiment record

## 1. Purpose and Current Status

This document is the working knowledge base for the TAS-UPF implementation and experiment environment built on FABRIC, OMEC BESS-UPF, pfcpsim, and Cisco TRex. It records the current architecture, source tree, runtime configuration, commands, debugging history, validated behavior, known limitations, and the next experimental steps. The intent is reproducibility: a future session should be able to resume from this document without reconstructing the environment from memory.

Current status as of August 18, 2026: the custom TasQueue module is compiled into BESS, exposed through runtime commands, inserted on the uplink egress path, configured with three QFI-based classes, and successfully validated in TAS mode for QFI 1. In the clean functional test, 100 packets were seen, 100 were enqueued, and 100 were released by TasQueue with no unknown-class drops. The measured maximum queue hold time was approximately 664 microseconds, which is consistent with the configured 1 ms hyperperiod and the QFI 1 gate window.

The major classification failure encountered during validation was traced to PFCP QER classification, not to the TasQueue metadata reader. Equal session and application MBR values caused the UPF session-QER heuristic to select the wrong QER as the session QER. This left the uplink application lookup using QER ID 0, whose QFI was 0, causing every packet to be classified as unknown by TasQueue. The fix was to make application MBR one kbps lower than session MBR before recreating the PFCP sessions.

- TAS mode value: TAS_MODE_TAS = 3.
- Configured active classes: QFI 1, QFI 2, QFI 3.
- Hyperperiod: 1,000,000 ns (1 ms).
- Slot size: 1,000 ns (1 microsecond).
- Current three windows: [0,333 us), [333,666 us), [666,1000 us).
- Default per-class queue size: 4096 packets.
- max_hold_ns in the current schedule: 2,000,000 ns (2 ms).
- Last clean TAS functional test: QFI 1, 100 packets, 100 enqueued, 100 released.
- TRex counters were cleared after the last displayed accumulated statistics, preparing for the next clean multi-QFI test.

## 2. Physical and Logical Topology

The experiment uses separate FABRIC nodes for the UE/traffic-generator side and the UPF side. The data plane has an N3-facing link and a separate physical return link. A third interface is dedicated to PFCP control. There is no MEC workload in this experiment and there is no independent physical N6 destination. The logical BESS core/N6 egress is mapped to the physical RETURN link from the UPF node to the UE node.

The uplink path under test is: TRex on the UE node generates GTP-U packets on N3; OMEC BESS-UPF on the UPF node decapsulates GTP-U, executes PDR/QER/FAR processing, applies TasQueue on the farForwardUAction egress path, and sends the decapsulated inner packet over the RETURN link to the UE node.

| Role | UE node | UPF node |
| --- | --- | --- |
| Management | 2610:e0:a04c:fab2:f816:3eff:fe80:7a53 | 2001:400:a100:3050:f816:3eff:fee4:37c9 |
| N3 IP | 10.10.10.2/24 | 10.10.10.1/24 |
| N3 interface | enp7s0np0 | enp7s0np0 |
| N3 MAC | 08:c0:eb:4e:b6:ba | 10:70:fd:e5:cd:f0 |
| RETURN IP | 10.20.20.2/24 | 10.20.20.1/24 |
| RETURN interface | enp8s0np0 | enp8s0np0 |
| RETURN MAC | 08:c0:eb:4e:b6:bb | 10:70:fd:e5:cd:f1 |
| CTRL IP | 10.30.30.2/24 | 10.30.30.1/24 |
| CTRL interface | enp9s0 | enp9s0 |
| CTRL MAC | ee:23:bf:32:1b:23 | 02:07:4e:13:d5:7e |
| Data NIC model | ConnectX-6 | ConnectX-6 |

**Logical uplink data path**
```text
TRex (node-ue)
  |
  | Ethernet / IPv4 / UDP 2152 / GTP-U
  | outer: 10.10.10.2 -> 10.10.10.1
  v
OMEC BESS-UPF (node-upf)
  |
  | GTP-U decapsulation
  | PDR -> appQERLookup -> sessionQERLookup -> FAR processing
  | executeFAR:farForwardUAction
  | Timestamp(attr_name="tas_enqueue_ns")
  | TasQueue(class_attr="qfi")
  v
UPF RETURN 10.20.20.1 / enp8s0np0
  |
  v
UE RETURN 10.20.20.2 / enp8s0np0
```

## 3. Project Layout and Important Paths

- UPF node project root: ~/TAS-UPF
- Pinned BESS source: ~/TAS-UPF/bess-src
- OMEC BESS pinned commit: ca50cc59642b4af6a92d79804a9cfb4af69784e6
- UPF repository/configuration: ~/TAS-UPF/bess-upf
- UE/pfcpsim/TRex lab: ~/TAS-UPF/pfcpsim-trex-lab
- FABRIC topology environment: ~/TAS-UPF/fabric-topology.env
- UPF setup script: ~/TAS-UPF/setup-upf.sh
- UE TRex profile: ~/TAS-UPF/pfcpsim-trex-lab/trex_tas.py
- PFCP slice/session script: ~/TAS-UPF/pfcpsim-trex-lab/start-slices.sh
- TRex source/build tree on UE: /opt/trex-core
- TRex runtime scripts: /opt/trex-core/scripts
- TRex config: /etc/trex_cfg.yaml
- TasQueue source: ~/TAS-UPF/bess-src/core/modules/tas_queue.cc and tas_queue.h
- BESS protobuf messages: ~/TAS-UPF/bess-src/protobuf/module_msg.proto
- Runtime BESS pipeline inside the container: /opt/bess/bessctl/conf/up4.bess

## 4. Container Images and Build State

The current BESS image combines the TAS scheduler with the previously reconstructed per-QoS slice statistics functionality and preserves the MLX5/ConnectX runtime. It was built from the pinned OMEC BESS tree using the project builder container because the host DPDK pkg-config environment was incompatible with the required OFED-related libraries.

The image was derived from the previous custom BESS image and overlaid with the newly built bessd binary, the generated Python protobuf module, and the modified up4.bess pipeline. The external sequential_update.so module was preserved.

- BESS image: moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
- PFCP image: moreirar/upf-pfcp:2.4.4-slice-metrics
- Preserved module: /bin/modules/sequential_update.so
- Validated capabilities: TasQueue module present, Qos read_stats command present, TAS protobuf messages present, modified up4.bess present, no missing runtime libraries reported during validation.

**Runtime image check observed**
```text
pfcpiface       moreirar/upf-pfcp:2.4.4-slice-metrics
bess-routectl   moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
bess            moreirar/upf-bess:2.4.4-tas-slice-metrics-mlx5
```

## 5. TasQueue Design

TasQueue is a runtime-configurable time-aware scheduler implemented as a BESS module with a process-side enqueue path and a task-side dequeue/release path. It is designed to support up to 64 internal classes, bounded preallocated queues, runtime mode changes, runtime schedule replacement, per-class statistics, and constant-time active-class selection in TAS mode through a precomputed calendar.

Classification is metadata-based. The current class_attr is qfi. The upstream appQERLookup writes a one-byte qfi metadata attribute, and TasQueue registers the same attribute as a one-byte read attribute. BESS assigned both writer and reader to metadata offset 21 in the validated runtime pipeline.

- Modes: PASSTHROUGH, QUEUE_DRAIN, STRICT_PRIORITY, TAS.
- Enum values confirmed from the running protobuf: PASSTHROUGH=0, QUEUE_DRAIN=1, STRICT_PRIORITY=2, TAS=3.
- Scheduler representation: precomputed calendar[slot] -> class.
- Per-class configuration: class_id, qfi, enabled, best_effort, window_start_ns, window_end_ns, max_hold_ns, priority, queue_size.
- Global schedule configuration: hyperperiod_ns, slot_ns, phase_offset_ns, late_policy.
- Queues are preallocated during Init; runtime schedule replacement does not allocate queue memory in the packet datapath.
- Runtime commands: set_schedule, set_mode, get_schedule, get_status, reset_stats.
- Schedule changes are rejected with EBUSY when backlog is present, preventing unsafe queue reinterpretation.
- The configured classification space is one byte internally; the experiment currently uses QFI values 1-3.

**Validated TasQueue metadata reader**
```text
class_attr_id_ = AddMetadataAttr(class_attr_name_, sizeof(uint8_t), AccessMode::kRead);
...
const uint8_t class_value = get_attr_with_offset<uint8_t>(offset, pkt);
return schedule.qfi_to_class[class_value];
```

**Validated QFI-to-class map construction**
```text
schedule->qfi_to_class.fill(kNoClass);
...
dst.qfi = static_cast<uint8_t>(cfg.qfi());
...
schedule->qfi_to_class[dst.qfi] = static_cast<int16_t>(class_id);
```

## 6. TasQueue Pipeline Integration

TasQueue is inserted only on the uplink FAR-forward path. A native BESS Timestamp module immediately upstream writes tas_enqueue_ns, allowing TasQueue to compute hold-time statistics. The existing flow-measure branch is preserved: both the measurement-enabled and measurement-disabled farForwardUAction paths converge through Timestamp and TasQueue before the physical RETURN routing module.

The classification metadata is produced before FAR execution. appQERLookup is declared with qfi as a one-byte output metadata value. During runtime inspection, appQERLookup showed qfi as write 1 byte at offset 21, while TasQueue showed qfi as read 1 byte at offset 21.

**TasQueue declaration in up4.bess**
```text
tasEnqueueTimestamp::Timestamp(attr_name="tas_enqueue_ns")

tasQueue::TasQueue(
    hyperperiod_ns=1000000,
    slot_ns=1000,
    default_queue_size=4096,
    burst=32,
    class_attr="qfi",
    mode=0,
    late_policy=0,
    phase_offset_ns=0,
    prefetch=True
)
```

**Relevant runtime path**
```text
executeFAR:farForwardUAction
    -> tasEnqueueTimestamp
    -> tasQueue
    -> enp8s0np0Routes
```

**appQERLookup declaration**
```text
appQERLookup::Qos(
    fields=[
        {'attr_name':'src_iface', 'num_bytes':1},
        {'attr_name':'qer_id', 'num_bytes':4},
        {'attr_name':'fseid', 'num_bytes':8}
    ],
    values=[{'attr_name':'qfi', 'num_bytes':1}],
    entries=parser.table_size_app_qer_lookup
)
```

## 7. Current Three-Class TAS Schedule

The current schedule divides a 1 ms hyperperiod into three contiguous windows. Because a 1 us slot is used, the first two classes receive 333 slots and the third receives 334 slots. This exactly fills the 1,000-slot hyperperiod. phase_offset_ns is zero. late_policy uses protobuf enum value 0, corresponding to the current DROP policy in the implementation.

The schedule was installed while the module was still in PASSTHROUGH mode, verified with get_schedule, and then TAS mode was activated. The schedule generation incremented as configuration changes were applied.

| Class | QFI | Window start | Window end | Window length | Priority | Queue | Max hold |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1 | 0 ns | 333,000 ns | 333 us | 0 | 4096 | 2 ms |
| 2 | 2 | 333,000 ns | 666,000 ns | 333 us | 1 | 4096 | 2 ms |
| 3 | 3 | 666,000 ns | 1,000,000 ns | 334 us | 2 | 4096 | 2 ms |

**Command used to install the three-class schedule**
```text
sudo docker exec bess python3 -c 'import sys; sys.path.insert(0,"/opt/bess"); from pybess.bess import BESS; b=BESS(); b.connect(); arg={"hyperperiod_ns":1000000,"slot_ns":1000,"phase_offset_ns":0,"classes":[{"class_id":1,"qfi":1,"enabled":True,"best_effort":False,"window_start_ns":0,"window_end_ns":333000,"max_hold_ns":2000000,"priority":0,"queue_size":4096},{"class_id":2,"qfi":2,"enabled":True,"best_effort":False,"window_start_ns":333000,"window_end_ns":666000,"max_hold_ns":2000000,"priority":1,"queue_size":4096},{"class_id":3,"qfi":3,"enabled":True,"best_effort":False,"window_start_ns":666000,"window_end_ns":1000000,"max_hold_ns":2000000,"priority":2,"queue_size":4096}]}; b.pause_all(); exec("try:
 r=b.run_module_command("tasQueue","set_schedule","TasQueueCommandSetScheduleArg",arg)
 print(r)
finally:
 b.resume_all()")'
```

## 8. PFCP Sessions and QFI Profiles

Three logical PFCP sessions are used as the traffic classes for the current TAS experiment. They are distinguished by base ID / uplink TEID, UE pool, and QFI. They are useful as three QoS classes for scheduler validation. Unless explicit 3GPP S-NSSAI information is later verified in the PFCP signaling, they should not be described as three independently validated network slices in a strict 3GPP sense.

The pfcpsim CreateSession path creates a common session QER with ID 0 and creates separate application QERs for the uplink and downlink PDRs. The requested QFI is applied to the application QERs. The uplink TEID is derived from the base ID in the current pfcpsim implementation.

| Logical class | Base ID / UL TEID | DL TEID (lab variable) | QFI | UE pool | Representative UE IP |
| --- | --- | --- | --- | --- | --- |
| 1 | 1 | 2 | 1 | 17.0.1.0/24 | 17.0.1.1 |
| 2 | 11 | 12 | 2 | 17.0.2.0/24 | 17.0.2.1 |
| 3 | 21 | 22 | 3 | 17.0.3.0/24 | 17.0.3.1 |

**slices.env core values**
```text
SLICE1_BASE_ID=1
SLICE1_UL_TEID=1
SLICE1_DL_TEID=2
SLICE1_QFI=1
SLICE1_UE_POOL=17.0.1.0/24
SLICE1_UE_IP=17.0.1.1
SLICE1_MBR_KBPS=1000000

SLICE2_BASE_ID=11
SLICE2_UL_TEID=11
SLICE2_DL_TEID=12
SLICE2_QFI=2
SLICE2_UE_POOL=17.0.2.0/24
SLICE2_UE_IP=17.0.2.1
SLICE2_MBR_KBPS=1000000

SLICE3_BASE_ID=21
SLICE3_UL_TEID=21
SLICE3_DL_TEID=22
SLICE3_QFI=3
SLICE3_UE_POOL=17.0.3.0/24
SLICE3_UE_IP=17.0.3.1
SLICE3_MBR_KBPS=1000000
```

## 9. Critical PFCP/QER Classification Bug and Fix

This was the key runtime bug discovered during the first TAS test. With the original start-slices.sh, session MBR and application MBR were identical. The UPF MarkSessionQer heuristic searches the QERs referenced across the PDRs and selects a session QER based on the largest uplink MBR. The comparison uses greater-than-or-equal, so an equal-MBR application QER can replace the intended session QER selection.

Observed symptom: the first session was reported as session QER ID 2 instead of QER ID 0. Equivalent misclassification occurred for the other sessions. Because the wrong QER was marked as session-level, the application lookup path could continue using QER ID 0. QER 0 is created as a session QER and does not carry the requested application QFI; its QFI is effectively 0. TasQueue only had mappings for QFI 1, 2, and 3, so every packet became an unknown class.

The clean fix for the experiment was to preserve the nominal 1,000,000 kbps session MBR while setting each application MBR to mbr - 1. That removes the tie without materially changing the offered-rate ceiling. The PFCP sessions were then removed and recreated. After the fix, the UPF logged session QER ID 0 for all three sessions, and the next TAS test correctly classified QFI 1.

**Original problematic start-slices.sh arguments**
```text
--session-mbr-uplink "$mbr" \
--session-mbr-downlink "$mbr" \
--app-mbr-uplink "$mbr" \
--app-mbr-downlink "$mbr"
```

**Applied fix**
```text
sed -i 's/--app-mbr-uplink "\$mbr"/--app-mbr-uplink "$((mbr - 1))"/; s/--app-mbr-downlink "\$mbr"/--app-mbr-downlink "$((mbr - 1))"/' ~/TAS-UPF/pfcpsim-trex-lab/start-slices.sh
```

**PFCP session recreation**
```text
cd ~/TAS-UPF/pfcpsim-trex-lab && ./stop-slices.sh all
cd ~/TAS-UPF/pfcpsim-trex-lab && ./start-slices.sh all
```

**Verification command**
```text
sudo docker logs pfcpiface 2>&1 | grep 'session QER found' | tail -n 6
```

**Correct observed result**
```text
session QER found. QER ID: 0
session QER found. QER ID: 0
session QER found. QER ID: 0
session QER found. QER ID: 0
session QER found. QER ID: 0
session QER found. QER ID: 0
```

## 10. TRex Build and Runtime Configuration

TRex v3.08 is built from source on the UE node. The Linux application uses DPDK internally. The ConnectX-6 NICs are controlled through mlx5. Because TRex requires an even number of ports, the N3 interface is configured as port 0 and the RETURN interface as port 1. The PFCP control interface is not assigned to TRex.

The local environment required the TRex no-ofed-check option, internal ibverbs/mlx5 compatibility symlinks, libnl packages, and kernel RDMA modules. The final server starts successfully with two 100 Gbps ConnectX-6 ports.

**Build commands**
```text
cd /opt/trex-core/linux_dpdk
sudo ./b configure
sudo ./b build
```

**Required compatibility symlinks**
```text
cd /opt/trex-core/scripts
sudo ln -sf ../external_libs/ibverbs/x86_64/libibverbs.so libibverbs.so.1
sudo ln -sf ../external_libs/ibverbs/x86_64/libmlx5.so libmlx5.so.1
```

**Kernel/RDMA prerequisites used**
```text
sudo apt-get install -y libnl-route-3-200 libnl-3-200
sudo apt-get install -y linux-modules-extra-$(uname -r)
sudo modprobe ib_uverbs
sudo modprobe mlx5_ib
```

**/etc/trex_cfg.yaml**
```text
- version: 2
  port_limit: 2
  port_mtu: 1500
  interfaces: ['07:00.0', '08:00.0']

  port_info:
    - src_mac: [0x08, 0xc0, 0xeb, 0x4e, 0xb6, 0xba]
      dest_mac: [0x10, 0x70, 0xfd, 0xe5, 0xcd, 0xf0]

    - src_mac: [0x08, 0xc0, 0xeb, 0x4e, 0xb6, 0xbb]
      dest_mac: [0x10, 0x70, 0xfd, 0xe5, 0xcd, 0xf1]
```

**Start the TRex server - Terminal A on node-ue**
```text
cd /opt/trex-core/scripts && sudo ./t-rex-64 -i --stl --no-ofed-check
```

**Open the TRex console - Terminal B on node-ue**
```text
cd /opt/trex-core/scripts && ./trex-console
```

## 11. Parametric TRex Traffic Profile

trex_tas.py is the parametric stateless profile used for the TAS experiment. It can select session 1, session 2, session 3, or all sessions. Each session maps to a distinct uplink TEID, QFI label for human-readable debugging, and inner UE source address. The QFI is not inserted into a GTP-U extension header by this traffic profile. The intended experiment relies on the UPF application-QER lookup to set the qfi metadata consumed by TasQueue.

The outer UDP source port was normalized to 2152 so the packet uses UDP 2152 -> 2152. The inner destination is the UE RETURN address 10.20.20.2 on UDP port 9000. Payload text includes session/baseID/TEID/QFI values for visual debugging only.

**Session map in trex_tas.py**
```text
SESSIONS = {
    1: {"base_id": 1,  "ul_teid": 1,  "qfi": 1, "inner_src": "17.0.1.1"},
    2: {"base_id": 11, "ul_teid": 11, "qfi": 2, "inner_src": "17.0.2.1"},
    3: {"base_id": 21, "ul_teid": 21, "qfi": 3, "inner_src": "17.0.3.1"},
}
```

**Known-good single-session test from the TRex console**
```text
start -p 0 -f /home/ubuntu/TAS-UPF/pfcpsim-trex-lab/trex_tas.py -t --session 1 --pps 100 --total 100
```

**Intended next multi-session test**
```text
start -p 0 -f /home/ubuntu/TAS-UPF/pfcpsim-trex-lab/trex_tas.py -t --session all --pps 100 --total 100
```

## 12. Runtime Command Reference

The BESS CLI command syntax requires the protobuf argument type after the module command. For EmptyArg commands, the correct form is command module <module> <command> EmptyArg. For schedule and mode changes, the Python BESS API was used because it accepts a Python dictionary and converts it to the protobuf request reliably.

**Inspect TasQueue module class and command signatures**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl show mclass TasQueue
```

**Get current schedule**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_schedule EmptyArg
```

**Get current status/statistics**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_status EmptyArg
```

**Reset statistics**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue reset_stats EmptyArg
```

**Activate TAS mode**
```text
sudo docker exec bess python3 -c 'import sys; sys.path.insert(0,"/opt/bess"); from pybess.bess import BESS; b=BESS(); b.connect(); b.pause_all(); exec("try:
 b.run_module_command("tasQueue","set_mode","TasQueueCommandSetModeArg",{"mode":3})
finally:
 b.resume_all()")'
```

**Return to PASSTHROUGH mode**
```text
sudo docker exec bess python3 -c 'import sys; sys.path.insert(0,"/opt/bess"); from pybess.bess import BESS; b=BESS(); b.connect(); b.pause_all(); exec("try:
 b.run_module_command("tasQueue","set_mode","TasQueueCommandSetModeArg",{"mode":0})
finally:
 b.resume_all()")'
```

**Confirm mode enum from the running protobuf**
```text
sudo docker exec bess python3 -c 'import sys; sys.path.insert(0,"/opt/bess/pybess/builtin_pb"); import module_msg_pb2 as m; d=m.TasQueueCommandSetModeArg.DESCRIPTOR; print([(f.name, f.type, [(v.name,v.number) for v in f.enum_type.values] if f.enum_type else None) for f in d.fields])'
```

**Inspect runtime modules and metadata offsets**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl show module appQERLookup
sudo docker exec bess /opt/bess/bessctl/bessctl show module tasQueue
```

**Inspect the active pipeline file**
```text
sudo docker exec bess grep -nE 'appQERLookup|executeFAR|farForwardUAction|tasEnqueueTimestamp|tasQueue' /opt/bess/bessctl/conf/up4.bess
```

## 13. First End-to-End Baseline Before TAS

Before TAS mode was enabled, the full path was validated in PASSTHROUGH mode. A 100-packet TRex session-1 test produced 100 transmit packets on port 0 and approximately 100 additional receive packets on the RETURN port after accounting for background traffic. TasQueue itself reported exactly 100 packets_seen and 100 packets_passthrough. This established that the custom BESS binary, GTP-U decapsulation, PFCP rules, FAR forwarding, TasQueue insertion, physical RETURN link, and TRex receive port were all connected correctly before enabling time-aware queuing.

**Baseline TasQueue status excerpt**
```text
schedule_generation: 1
process_calls: 100
packets_seen: 100
packets_passthrough: 100
```

> **Note:** The very large task_calls value observed in idle operation is a separate implementation/performance consideration. The TasQueue task is being polled continuously, so task_calls and task_cycles grow rapidly even when no packets are queued. This should be addressed or at least measured explicitly before using those counters as a CPU-efficiency claim.

## 14. Failed First TAS Test: Unknown Class Drops

The first TAS-mode test was intentionally small: 100 packets for session 1 / intended QFI 1 at 100 packets per second. The result was a complete classification failure, not a time-window failure. TasQueue reported packets_seen=100 and unknown_class_drops=100.

Debugging showed that the TasQueue QFI reader was technically correct. appQERLookup wrote qfi as one byte at metadata offset 21, TasQueue read qfi as one byte at the same offset, and appQERLookup matched all 200 packets accumulated across tests through its normal forwarding gate with zero lookup-fail packets. The QFI-to-class map in TasQueue was also correctly built. This narrowed the fault to the QFI value being written by the active QER rule. The PFCP session-QER heuristic then revealed the actual root cause described in Section 9.

**Failure status excerpt**
```text
mode: TAS_MODE_TAS
active_classes: 3
process_calls: 100
packets_seen: 100
unknown_class_drops: 100
```

**Metadata alignment observed**
```text
appQERLookup: qfi write 1 bytes at offset 21
tasQueue:     qfi read  1 bytes at offset 21
```

## 15. Successful TAS Functional Test

After fixing the QER MBR tie, removing and recreating all PFCP sessions, reactivating TAS mode, and resetting TasQueue statistics, the exact same 100-packet QFI 1 test succeeded.

All 100 packets were classified, enqueued, and released. No unknown-class drop counter was emitted in the protobuf status response, which indicates zero for that default-valued counter. The class-1 peak occupancy was one packet because the offered rate was very low relative to the gate frequency. The average hold time was 181,779.75 ns (about 181.8 microseconds). The maximum hold time was 664,079 ns (about 664.1 microseconds).

The maximum is physically consistent with the QFI 1 gate. QFI 1 is open for 333 us and closed for the remaining 667 us of the 1 ms hyperperiod. A packet arriving immediately after its gate closes can wait almost 667 us for the next opening. The observed 664 us maximum is therefore a strong sanity check that the scheduler is actually honoring the configured gate timing rather than simply forwarding packets immediately.

**Successful status excerpt**
```text
mode: TAS_MODE_TAS
schedule_generation: 5
active_classes: 3
process_calls: 100
packets_seen: 100
packets_enqueued: 100
packets_released: 100

class_id: 1
qfi: 1
enabled: true
queue_size: 4096
peak_occupancy: 1
enqueued: 100
released: 100
hold_ns_sum: 18177975
hold_ns_max: 664079
```

**Derived hold-time values**
```text
mean hold = 18,177,975 ns / 100 = 181,779.75 ns = 181.78 us
max hold  = 664,079 ns = 664.08 us
```

## 16. TRex Statistics Interpretation

TRex global/port statistics are useful but must be interpreted carefully because the counters accumulate until clear is run. After multiple tests, the displayed statistics showed 200 transmitted packets on port 0 and 138 received packets on port 1, plus background packets. Those values could not be assigned exclusively to the last 100-packet TAS trial because they included earlier traffic. The TasQueue internal counters were therefore the clean evidence for the scheduler test.

Immediately after the displayed accumulated statistics, the TRex console clear command was executed. The next traffic run can therefore be treated as a clean TRex counter interval. TasQueue counters were not reset by the TRex clear operation; they must be reset separately with reset_stats when a clean scheduler interval is required.

**Clear TRex counters**
```text
clear
```

**Display TRex statistics**
```text
stats
```

## 17. Recommended Three-Terminal Operating Pattern

Use three terminals and keep each one dedicated to a single role. This avoids confusion between the TRex server process, the interactive TRex console, and UPF/BESS commands.

| Terminal | Node | Purpose | Typical command/prompt |
| --- | --- | --- | --- |
| A | node-ue | TRex server | sudo ./t-rex-64 -i --stl --no-ofed-check |
| B | node-ue | TRex interactive console | trex> |
| C | node-upf | BESS/UPF inspection and runtime control | docker exec bess ... |

**Terminal A - server**
```text
cd /opt/trex-core/scripts
sudo ./t-rex-64 -i --stl --no-ofed-check
```

**Terminal B - console**
```text
cd /opt/trex-core/scripts
./trex-console
```

**Terminal C - quick TAS status**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_status EmptyArg
```

## 18. Clean Test Procedure from the Current State

The following is the recommended sequence for a reproducible functional experiment. The current environment already has the PFCP sessions recreated with the MBR tie fix and the TAS schedule installed. If the system has been restarted, re-establish the PFCP sessions and verify the schedule before continuing.

**Step 1 - verify PFCP session-QER classification on node-upf**
```text
sudo docker logs pfcpiface 2>&1 | grep 'session QER found' | tail -n 6
```

**Step 2 - verify current TAS schedule on node-upf**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_schedule EmptyArg
```

**Step 3 - activate TAS mode on node-upf**
```text
sudo docker exec bess python3 -c 'import sys; sys.path.insert(0,"/opt/bess"); from pybess.bess import BESS; b=BESS(); b.connect(); b.pause_all(); exec("try:
 b.run_module_command("tasQueue","set_mode","TasQueueCommandSetModeArg",{"mode":3})
finally:
 b.resume_all()")'
```

**Step 4 - reset TasQueue statistics on node-upf**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue reset_stats EmptyArg
```

**Step 5 - clear TRex counters in trex>**
```text
clear
```

**Step 6 - run session 1 / QFI 1 in trex>**
```text
start -p 0 -f /home/ubuntu/TAS-UPF/pfcpsim-trex-lab/trex_tas.py -t --session 1 --pps 100 --total 100
```

**Step 7 - inspect scheduler result on node-upf**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_status EmptyArg
```

**Step 8 - inspect clean TRex counters in trex>**
```text
stats
```

**Step 9 - next test: all three classes simultaneously in trex>**
```text
start -p 0 -f /home/ubuntu/TAS-UPF/pfcpsim-trex-lab/trex_tas.py -t --session all --pps 100 --total 100
```

## 19. What to Validate in the Next Multi-QFI Test

- Total TasQueue packets_seen should equal the total traffic generated for all three sessions, excluding no background traffic because TasQueue only sees the intended forwarding path.
- packets_enqueued should equal packets_released when the load is low and no max-hold or queue overflow condition is triggered.
- Each class should report its own enqueued and released counters. With --session all --pps 100 --total 100, the expected profile behavior is 100 packets per session, therefore 300 total, assuming the current trex_tas.py implementation creates one stream per selected session.
- unknown_class_drops should remain zero.
- peak_occupancy should remain low at 100 pps per class; higher offered rates are needed to exercise queue buildup.
- hold_ns_max should differ by arrival phase but remain consistent with each class gate closure interval and max_hold_ns.
- TRex port 0 TX and port 1 RX should be compared after clear. Account for any residual link-layer/background packets visible on either port.
- Verify QFI 2 and QFI 3 specifically before increasing load. This also validates TEID 11 and TEID 21, UE addresses 17.0.2.1 and 17.0.3.1, and the corresponding PFCP rules.

## 20. Experiment Matrix for Reviewer-Grade Evaluation

After functional correctness is established for all three classes, the experiment should move from debugging to a controlled evaluation matrix. Two scalability experiments are useful because they answer different questions: scheduler scalability with fixed total offered load, and system scalability with fixed per-class load.

For scheduler scalability, increase K while holding aggregate offered load approximately constant. This isolates the overhead of the number of active classes, calendar size, queue bookkeeping, and runtime scheduling logic. For system scalability, increase K while holding per-class offered load constant. Aggregate load then grows with K until the data path saturates, showing end-to-end capacity and queue behavior.

| Dimension | Suggested values | Purpose |
| --- | --- | --- |
| Active classes K | 1, 2, 4, 8, 16, 32, 63/64 | Scheduler and system scalability |
| Hyperperiod | e.g., 0.25, 0.5, 1, 2, 5 ms | Timing sensitivity |
| Window allocation | equal, weighted, asymmetric | Gate allocation sensitivity |
| Offered load | low to saturation | Queueing and throughput |
| Packet size | small, medium, MTU-sized, mixed | Packet-rate vs bit-rate stress |
| Queue size | selected bounded values <= physical preallocation | Overflow sensitivity |
| Mode | PASSTHROUGH, STRICT_PRIORITY, TAS | Baseline comparison |
| Phase offset | 0 and controlled non-zero offsets | Timing alignment/conformance |

> **Note:** Do not automatically claim 64 standard 5G QFIs as distinct standardized flows without checking the exact QFI value constraints and how the experiment maps internal class IDs to standards-compliant QFI values. The TasQueue implementation supports up to 64 internal classes, but standards wording should be precise.

## 21. Metrics to Preserve for the Dataset

- Per-run identifiers: timestamp, Git commit/build ID, image tags, schedule generation, mode, offered-load configuration, TRex profile arguments.
- Topology/config: hyperperiod_ns, slot_ns, phase_offset_ns, late_policy, active class count, each class window, queue limit, max_hold_ns, priority.
- Traffic-generator counters: TX packets/bytes, RX packets/bytes, errors, drop rate, offered pps/bps, packet size, run duration.
- TasQueue global counters: packets_seen, packets_passthrough, packets_enqueued, packets_released, unknown_class_drops, queue-full drops, late drops/releases if exposed, process_calls, task_calls, process_cycles, task_cycles, max process/task cycles.
- TasQueue per-class counters: enqueued, released, drops, current occupancy, peak occupancy, hold_ns_sum, hold_ns_max, and any later-added percentile/histogram fields.
- UPF/PFCP verification: active PDR/QER/FAR rule counts, session-QER identification, QFI mapping, relevant F-SEIDs and PDR IDs when needed.
- CPU/resource metrics: BESS worker CPU, task polling overhead, host CPU, NIC counters, and any available energy metrics if the final study includes energy.
- Derived metrics: throughput, loss ratio, mean/max hold time, gate-conformance rate, latency/jitter summaries, fairness/weighted allocation where relevant.

## 22. Known Limitations and Engineering Risks

- Exact late-packet semantics: max_hold is checked when the packet is selected/dequeued. It is not currently an independent exact-expiry timer while the gate is closed.
- RELEASE late policy semantics: the current implementation should be reviewed carefully if the intended meaning is to release an expired packet immediately outside its gate. The present implementation may not provide that exact semantic.
- Task polling overhead: task_calls grows extremely rapidly even during idle periods. This can distort CPU/cycle metrics and may require task blocking, adaptive polling, or at minimum explicit accounting in the evaluation.
- Latency measurement: current TRex traffic confirms packet movement and provides port counters, but the existing profile does not yet provide a clean one-way per-packet latency series for decapsulated return packets. TasQueue hold-time statistics are currently the strongest direct scheduler-delay metric.
- Accumulated TRex counters: always run clear before a measurement interval.
- Accumulated TasQueue counters: always run reset_stats before a measurement interval.
- PFCP QER heuristic dependency: preserve the session-MBR > application-MBR relation unless the UPF session-QER selection logic is changed. Equal values can reproduce the QFI=0 classification failure.
- Terminology: the three current traffic profiles are verified PFCP sessions/classes with distinct QFI/TEID/UE pools; S-NSSAI-based slice isolation has not yet been established.
- Runtime reconfiguration with backlog is intentionally rejected. Experiments on dynamic schedule changes must drain queues or use an explicitly designed transition protocol.

## 23. High-Value Debugging Checklist

**A. TAS reports unknown_class_drops**
```text
1. show module appQERLookup
2. show module tasQueue
3. Confirm qfi writer and reader are both 1 byte and share the same metadata offset.
4. Confirm appQERLookup traffic is not going to its fail gate.
5. Check PFCP logs for "session QER found".
6. Confirm QER ID 0 is the session QER after the MBR tie fix.
7. Confirm get_schedule includes the QFI value that should arrive.
8. Only then modify TasQueue classification code.
```

**B. Traffic transmits but nothing returns**
```text
1. Confirm PFCP association and sessions are active.
2. Confirm pdrLookup rule count.
3. Confirm TEID matches the session base ID (1, 11, 21 in current profiles).
4. Confirm executeFAR farForwardUAction path reaches tasQueue.
5. Temporarily switch TasQueue to PASSTHROUGH to separate forwarding from scheduling.
6. Check TRex port 0 TX and port 1 RX after clear.
7. Check UPF RETURN route/interface state.
```

**C. Schedule does not appear to take effect**
```text
1. get_schedule EmptyArg
2. Verify schedule_generation changed.
3. get_status EmptyArg
4. Confirm mode: TAS_MODE_TAS.
5. Confirm active_classes is non-zero.
6. reset_stats.
7. Send a low-rate single-QFI test.
8. Confirm packets_enqueued and packets_released increase instead of packets_passthrough.
```

## 24. Minimal Recovery Procedure After a Restart

**node-upf: start the UPF stack**
```text
cd ~/TAS-UPF/bess-upf && ./start-upf.sh
```

**node-ue: start/recreate PFCP sessions**
```text
cd ~/TAS-UPF/pfcpsim-trex-lab && ./start-slices.sh all
```

**node-upf: verify session-QER classification**
```text
sudo docker logs pfcpiface 2>&1 | grep 'session QER found' | tail -n 6
```

**node-upf: verify pipeline module**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl show module tasQueue
```

**node-upf: verify or reinstall schedule**
```text
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_schedule EmptyArg
```

**node-ue Terminal A: start TRex server**
```text
cd /opt/trex-core/scripts && sudo ./t-rex-64 -i --stl --no-ofed-check
```

**node-ue Terminal B: open console**
```text
cd /opt/trex-core/scripts && ./trex-console
```

**node-upf: activate TAS and reset counters**
```text
sudo docker exec bess python3 -c 'import sys; sys.path.insert(0,"/opt/bess"); from pybess.bess import BESS; b=BESS(); b.connect(); b.pause_all(); exec("try:
 b.run_module_command("tasQueue","set_mode","TasQueueCommandSetModeArg",{"mode":3})
finally:
 b.resume_all()")'
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue reset_stats EmptyArg
```

**trex>: clear and run a smoke test**
```text
clear
start -p 0 -f /home/ubuntu/TAS-UPF/pfcpsim-trex-lab/trex_tas.py -t --session 1 --pps 100 --total 100
```

## 25. Source-Level Reference Notes

The following source-level behaviors were explicitly checked while debugging. They are useful anchors when future behavior appears inconsistent with the current experiment.

- OMEC BESS Qos writes metadata values using typed set_attr operations; a one-byte value is written with uint8_t.
- BESS module attributes are registered by name and size through the shared metadata pipeline; matching attribute names share the pipeline metadata layout.
- pfcpsim CreateSession exposes a --qfi option and passes the requested QFI into the CreateSessionRequest.
- pfcpsim creates a session QER with ID 0 and application QERs for the individual PDRs; the application QERs are built with WithQFI(qfi).
- The UPF parses QFI from the PFCP QER and stores it in its qer structure.
- The UPF MarkSessionQer function identifies a session-level QER from QERs referenced by all PDRs, using MBR-based selection. Equal MBR values can cause a later QER to become the selected session QER because the comparison is >=.
- BESS runtime module commands require the protobuf argument type in the CLI; the Python BESS client converts dictionaries to protobuf requests for run_module_command.

> **Note:** Upstream repositories used during the debugging session: omec-project/bess, omec-project/upf, omec-project/pfcpsim, and cisco-system-traffic-generator/trex-core. The local BESS tree is pinned to ca50cc59642b4af6a92d79804a9cfb4af69784e6.

## 26. Exact Current Checkpoint

At the end of the documented session, TRex global counters were cleared using the interactive clear command. The PFCP sessions were active and had been recreated after the MBR tie fix. The TasQueue schedule contained all three QFI classes and TAS mode had been activated. The last completed scheduler test was the successful QFI 1 run with 100 packets. TasQueue statistics still contain that 100-packet successful run unless reset_stats has been executed again after this checkpoint.

The immediate next action is a clean three-class test. Reset TasQueue statistics, keep TRex counters cleared, run --session all --pps 100 --total 100, inspect get_status, then inspect TRex stats. If all three per-class counters report 100 enqueued and 100 released, proceed to higher-rate queueing and scalability experiments.

**Next clean run**
```text
# node-upf
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue reset_stats EmptyArg

# trex>
start -p 0 -f /home/ubuntu/TAS-UPF/pfcpsim-trex-lab/trex_tas.py -t --session all --pps 100 --total 100

# node-upf
sudo docker exec bess /opt/bess/bessctl/bessctl command module tasQueue get_status EmptyArg

# trex>
stats
```

