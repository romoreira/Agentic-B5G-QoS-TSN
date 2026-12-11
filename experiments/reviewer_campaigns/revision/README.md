# Revision campaign (COMCOM-D-26-04130)

Status: **implemented and tested offline; preflight on FABRIC pending.**

Every block answers literal reviewer items from the `Plano de Revisão` sheet.
The matrix lives in `campaign.json` and has 10 repetitions per condition.

| Block | Reviewer items | What is measured | Runs |
| --- | --- | --- | ---: |
| B1 conformance | ED-1, R1-M1a/c/d/h, M2b–d, m15, m16, m22 | E1 point, 4 modes; C over sent, hold, late-phase, C\*/H\* inputs, per-packet fate | 40 |
| B2 operating points | R1-M1e, m19, m23 | T ∈ {200, 500, 2000} µs, frame ∈ {128, 1024, 1500} B, ρ ∈ {0.1, 0.5, 0.9, 1.05}, queue ∈ {64, 256}, Poisson, ON/OFF, K ∈ {8, 16, 32, 63}; 4 modes | 720 |
| B3 industrial | ED-3, R1-M5a, M5c, m20 | Original K=32, ρ=1.05 case; 4 modes, paired seeds; loss localised per sink | 40 |
| B5 sync + PDV | R1-M4d, m16 | Talker launched on CLOCK_REALTIME to hit window start + 20 µs; declared PDV normal(3σ, σ), σ ∈ {0 … 200} µs | 120 |
| B7 best effort | R1-m14 | K=4, 3 × 250 µs reserved + residual best effort; BE throughput vs passthrough | 80 |
| B6 stock UPF | R1-m6, R1-M1c | Unmodified OMEC pipeline at the E1 point and the industrial point | 20 |
| B4 capacity | R1-M3c, M3e | Policer at 100 Gb/s; lossless Mpps per core per mode and frame size (78, 512, 1500 B); cycles per packet per TC | 12 searches |

The UPF is redeployed only when the profile changes, in the order
`tas → stock → tas-nopol` (`upf/deploy-profile.sh`, called over SSH).

### What each run stores

`results/revision/<campaign>/runs/<id>/` holds:

- the config and the requested and actual schedule;
- warm-up artefacts, which are discarded from the analysis;
- the TX capture (`tx.pcapng`, probes only) and the RETURN hardware RX capture (`rx_hw.pcap`);
- the TasQueue trace (`trace.bin`);
- UPF counters before and after: every Sink, port, TC and TasQueue status;
- the RETURN NIC delta;
- `packets.csv`, `per_session.csv`, `validation.json` and `summary.json`.

The campaign directory also holds `state.json`, `master.log`, `failures.log`,
and one `<block>.csv` per block, with one row per session per run.

### Declared substitutions

These have to be stated in the paper:

- **B3:** the original QFI2 video pcap is not on this slice. A 24.044592 Mb/s
  CBR proxy with 1400 B frames replaces it. Every other parameter comes from
  `run_reliability_short.sh`. `max_hold` is 2 ms.
- **B5:** the PDV is a declared distribution, not a measured 5G trace. The
  realised TX phase comes from the TX capture, and the arrival phase comes
  from the trace.
- **Gate-to-wire (R1-M2e):** not measurable on this NIC (no DPDK mlx5 TX
  timestamp). `release_to_rx` is reported under that name.
- **Rates** are L2 frame bits without FCS. ρ is relative to the 1 Gb/s slice
  policer.

## Commands (node-ue, repository root)

```bash
export PYTHONPATH=/opt/trex-current/automation/trex_control_plane/interactive
export FABRIC_TOPOLOGY_CONFIG=$PWD/fabric-topology.env
R=experiments/reviewer_campaigns/revision

python3 $R/tests/test_revision_offline.py      # offline, any machine
bash $R/run_campaign.sh preflight              # ~30-40 min, all 3 profiles
bash $R/run_campaign.sh status
bash $R/run_campaign.sh start                  # full campaign, ~9-11 h
bash $R/run_campaign.sh tail
bash $R/run_campaign.sh stop                   # graceful
bash $R/run_campaign.sh resume results/revision/<dir>
```

On node-upf, `fabric-topology.env` must hold the current slice MACs
(`cp ~/tas-upf-rebuild-logs/fabric-topology-cern.env fabric-topology.env`).
Both nodes must be on the same commit.

## Analysis (after the campaign)

```bash
python3 experiments/reviewer_campaigns/revision/analyze_revision.py results/revision/<campaign>
# -> results/revision/<campaign>/analysis/{summary.md, tables/*.csv|.tex, figures/*.pdf|.png}
```

`summary.md` holds one compact section per block, with the reviewer items
that each section answers. Only valid runs are used. Intervals are 95 %
Student t over repetitions. The paired tests are exact Wilcoxon, TAS against
each baseline, paired on the same seed. `tests/test_analyze_synthetic.py`
exercises the script on a synthetic campaign.
