# SliceTAS campaign guide

## Purpose

This campaign runs a repeatable validation of the current SliceTAS calendar ring implementation against the original UPF datapath.

The current campaign is running the following comparison.

| Condition | Image | Meaning |
|---|---|---|
| B0 | `upf-bess:2.4.2-dev-mlx5` | Original UPF, no SliceTAS |
| M | `upf-bess:slicetas` | SliceTAS calendar ring with three temporal classes and one best effort class |

The goal of this campaign is not only to check internal BESS counters. The campaign also captures packets at the TRex receiver side and exports `rx_packets.csv`, so the result can later be used to inspect inter arrival time, packet delay variation, burstiness, and class level behavior at the N6 receiver.

## Why this campaign matters

The internal SliceTAS counters already validated that the module can classify four traffic classes and enforce a logical calendar ring at the UPF egress.

The validated class mapping is.

| Class | Inner UDP source port | Role |
|---|---:|---|
| Class 1 | `10001` | Most time constrained temporal class |
| Class 2 | `10011` | Intermediate temporal class |
| Class 3 | `10021` | Less constrained temporal class |
| Best effort | `10031` | Non temporal traffic |

The SliceTAS method currently configures three temporal windows and leaves the fourth flow as best effort.

| Class | Window in 1 ms hyperperiod |
|---|---|
| Class 1 | `0 us` to `200 us` |
| Class 2 | `200 us` to `450 us` |
| Class 3 | `450 us` to `700 us` |
| Best effort | Remaining space outside the configured temporal flows |

This is KeepON inspired in the sense that it uses a cyclic calendar ring and class specific transmission windows. It is not the same as KeepON at the hardware level, because this implementation currently gates packets inside BESS before the downstream DPDK, PMD, NIC queue, and physical wire path. The receiver side capture is therefore essential, because it shows whether the logical timing structure survives after the rest of the datapath.

## What is running now

The current final command launches a `nohup` campaign from the UPF repository.

```bash
cd ~/Agentic-B5G-QoS-TSN/tsn/upf
mkdir -p campaign_logs

nohup env \
  TREX_HOST=ubuntu@192.168.90.2 \
  TREX_TOOLKIT=/home/ubuntu/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit \
  B0_IMAGE=upf-bess:2.4.2-dev-mlx5 \
  M_IMAGE=upf-bess:slicetas \
  B1_IMAGE=upf-bess:slicetas \
  B2_IMAGE=upf-bess:slicetas \
  CONDITIONS="B0 M" \
  REPS=10 \
  DURATION=60 \
  DT=1.0 \
  CAPTURE_LIMIT=50000 \
  COPY_RX_PCAP=0 \
  DELETE_REMOTE_PCAP=1 \
  ./experiments/slicetas_campaign/run_campaign.sh \
  > campaign_logs/b0_vs_m_final_$(date +%Y%m%d_%H%M%S).log 2>&1 &
```

This runs 20 total executions.

| Condition | Repetitions | Duration per repetition |
|---|---:|---:|
| B0 | 10 | 60 s |
| M | 10 | 60 s |

Each repetition uses a deterministic seed based on `BASE_SEED + rep`, where the default `BASE_SEED` is `1000`.

## What the script does in each repetition

For each condition and repetition, the campaign performs the following steps.

1. Starts the selected BESS image.
2. Loads `/opt/bess/bessctl/conf/up4.bess` inside the BESS container.
3. Starts `bess-routectl` attached to the running BESS container PID namespace.
4. Restarts `pfcpiface`.
5. Uses SSH to the TRex host at `ubuntu@192.168.90.2`.
6. Runs `setup_pfcpsim.sh` on the TRex host to recreate PFCP sessions.
7. Starts the four slice GTP U traffic generator.
8. Captures RX side packets on TRex.
9. Converts the temporary RX PCAP into `rx_packets.csv`.
10. Deletes the remote `rx.pcap` when `DELETE_REMOTE_PCAP=1`.
11. Copies CSV, JSONL, logs, and counters back to the UPF repository.
12. Appends the SliceTAS counters to the campaign level `summary.csv`.

## Generated result structure

Each campaign is written under.

```bash
~/Agentic-B5G-QoS-TSN/tsn/upf/results/slicetas_<timestamp>/
```

Expected structure.

```text
results/slicetas_<timestamp>/
  summary.csv
  B0/
    rep_1_seed_1001/
      meta.env
      trex_run.log
      trex_targets.csv
      trex_targets.jsonl
      rx_packets.csv
      upf_before.txt
      upf_after.txt
      slicetas_samples.log
      bess_start.log
      bess_after.log
      pfcpiface_after.log
      routectl_after.log
    ...
  M/
    rep_1_seed_1001/
      meta.env
      trex_run.log
      trex_targets.csv
      trex_targets.jsonl
      rx_packets.csv
      upf_before.txt
      upf_after.txt
      slicetas_samples.log
      bess_start.log
      bess_after.log
      pfcpiface_after.log
      routectl_after.log
    ...
```

## Main output files

| File | Meaning |
|---|---|
| `summary.csv` | One line per repetition with parsed SliceTAS counters |
| `rx_packets.csv` | Receiver side packet sample from TRex RX capture |
| `trex_targets.csv` | Generated traffic targets per time step |
| `trex_targets.jsonl` | Same target data in JSONL format |
| `upf_after.txt` | Final BESS module counters and drop counters |
| `slicetas_samples.log` | Periodic SliceTAS samples during the run |
| `trex_run.log` | Traffic generation and RX capture log |

## Disk usage policy

The campaign intentionally avoids storing PCAP files by default.

```bash
COPY_RX_PCAP=0
DELETE_REMOTE_PCAP=1
```

This means.

| Variable | Effect |
|---|---|
| `COPY_RX_PCAP=0` | Do not copy `rx.pcap` from TRex to the UPF results directory |
| `DELETE_REMOTE_PCAP=1` | Delete the temporary `rx.pcap` on the TRex host after conversion to CSV |
| `CAPTURE_LIMIT=50000` | Store only 50k received packets per repetition |

The resulting `rx_packets.csv` is much smaller and is enough for initial inter arrival and class level analysis.

To verify that no local PCAP was kept.

```bash
find results -name "rx.pcap" -ls
```

To remove old local PCAP files.

```bash
find results -name "rx.pcap" -type f -print -delete
```

To remove old remote PCAP files on the TRex host.

```bash
ssh ubuntu@192.168.90.2 '
find /home/ubuntu/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit/runs/slicetas_campaign \
  -name "rx.pcap" -type f -print -delete 2>/dev/null || true
'
```

## How to monitor a running campaign

Show the live campaign log.

```bash
tail -f campaign_logs/b0_vs_m_final_*.log
```

Check whether the campaign is still running.

```bash
pgrep -af run_campaign.sh
```

Check running containers.

```bash
sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

## How to inspect the latest campaign

```bash
cd ~/Agentic-B5G-QoS-TSN/tsn/upf

LATEST=$(ls -td results/slicetas_* | head -1)

echo "$LATEST"
cat "$LATEST/summary.csv"
```

Check all receiver CSV files.

```bash
find "$LATEST" -name "rx_packets.csv" -exec sh -c '
  echo === $1 ===
  wc -l "$1"
  head -5 "$1"
  echo class1 $(grep -c class1 "$1" || true)
  echo class2 $(grep -c class2 "$1" || true)
  echo class3 $(grep -c class3 "$1" || true)
  echo besteffort $(grep -c besteffort "$1" || true)
' _ {} \;
```

Check that PCAP files were not stored locally.

```bash
find "$LATEST" -name "rx.pcap" -ls
```

## Expected result of the B0 versus M campaign

For all repetitions, we expect valid `rx_packets.csv` files with approximately `CAPTURE_LIMIT + 1` lines, including the CSV header.

Expected line count with `CAPTURE_LIMIT=50000`.

```text
50001 rx_packets.csv
```

Each file should contain packets from the four classes.

```text
class1 > 0
class2 > 0
class3 > 0
besteffort > 0
```

For the M condition, `summary.csv` should show SliceTAS counters consistent with the current validated behavior.

```text
seen > 0
fwd > 0
enq > 0
deq > 0
drop = 0
crit_enq > 0
be_enq > 0
crit_deq > 0
be_deq > 0
crit_escape = 0
be_in_crit = 0
src10001 > 0
src10011 > 0
src10021 > 0
src10031 > 0
src_other = 0
src_missing = 0
```

For the B0 condition, `sliceTAS` may not exist. That is expected. The receiver side CSV remains the key output for B0.

## How to stop a running campaign

```bash
pkill -f run_campaign.sh
```

Then check and clean containers only if needed.

```bash
sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

## Notes about B1 and B2

The current final campaign only runs B0 and M because the images below do not exist yet.

```text
upf-bess:exp-phase1
upf-bess:exp-phase2
```

Do not run a final four condition experiment by pointing B1 and B2 to `upf-bess:slicetas`. That is acceptable only for script debugging and invalid for results.

The final four condition campaign should use frozen and distinct images.

| Condition | Required image | Meaning |
|---|---|---|
| B0 | `upf-bess:2.4.2-dev-mlx5` | Original UPF |
| B1 | `upf-bess:exp-phase1` | SliceTAS inserted in passthrough mode |
| B2 | `upf-bess:exp-phase2` | SliceTAS internal FIFO queue without temporal gate |
| M | `upf-bess:slicetas` | SliceTAS calendar ring |

Once B1 and B2 are created, run the complete campaign.

```bash
cd ~/Agentic-B5G-QoS-TSN/tsn/upf
mkdir -p campaign_logs

nohup env \
  TREX_HOST=ubuntu@192.168.90.2 \
  TREX_TOOLKIT=/home/ubuntu/Agentic-QoS-Sensing-through-Latent-Space/trex_4slice_noise_toolkit \
  B0_IMAGE=upf-bess:2.4.2-dev-mlx5 \
  B1_IMAGE=upf-bess:exp-phase1 \
  B2_IMAGE=upf-bess:exp-phase2 \
  M_IMAGE=upf-bess:slicetas \
  CONDITIONS="B0 B1 B2 M" \
  REPS=10 \
  DURATION=60 \
  DT=1.0 \
  CAPTURE_LIMIT=50000 \
  COPY_RX_PCAP=0 \
  DELETE_REMOTE_PCAP=1 \
  ./experiments/slicetas_campaign/run_campaign.sh \
  > campaign_logs/full_4cond_final_$(date +%Y%m%d_%H%M%S).log 2>&1 &
```

## What this campaign can support

This campaign can support a strong first comparison between the original UPF and the SliceTAS logical calendar ring.

It can answer.

```text
Does the SliceTAS calendar ring change the receiver side packet timing pattern compared with the original UPF
Does the logical ring preserve the four class structure at the receiver
Does the method introduce drops, leakage, or best effort transmission inside temporal windows
```

It does not yet prove hardware level KeepON equivalence. That would require either showing that the logical timing survives the DPDK and NIC path at the receiver, or implementing a physical dummy based ring closer to the NIC transmission path.

## Suggested next analysis after the run

Use `rx_packets.csv` to compute per class.

```text
inter arrival time
mean inter arrival time
standard deviation of inter arrival time
P95 and P99 inter arrival time
packet delay variation proxy
burst size
receiver side class share
```

Then compare B0 against M across the 10 repetitions with mean and 95 percent confidence intervals.
