# 🧪 Running the campaigns

Prerequisite: the [testbed](testbed.md) is up, both nodes are on the same commit, and the
runner can reach node-upf over SSH. All commands run on 🖥️ **node-ue** from the repository root.

## 🎯 Campaign B: synchronized receiver timing

One runner executes every block unattended (`nohup`), switches TasQueue modes and UPF profiles
on node-upf over SSH, captures each run and joins the records per probe.

```bash
R=campaigns/B/revision/run_campaign.sh
bash $R preflight          # one short run per block, all three UPF profiles (~40 min)
bash $R start              # full matrix (~10 h); add --blocks B1_conformance,... to select
bash $R status             # progress
bash $R tail               # follow master.log
bash $R stop               # graceful stop after the current run
bash $R resume results/revision/<campaign>
```

| Block | Configuration | Runs |
|---|---|---:|
| B1 conformance | probes only, T = 1 ms, K = 3; passthrough, drain, strict, TAS | 40 |
| B6 unmodified UPF | stock image at the B1 point and at the B3 point | 20 |
| B2 operating points | T, frame size, load, queue size, traffic model, K ∈ {8, 16, 32, 63} | 720 |
| B3 congestion | K = 32, critical 125 µs window, ON/OFF background at 1.05 × slice rate | 40 |
| B4 capacity | 100 Gb/s meter, 0.01–4 Mpps, 78/512/1500 B, 2 trials per rate | grid |
| B7, B7b best effort | 3 × 250 µs reserved + 250 µs residual; 100–4000 Mb/s | 140 |

Matrix and parameters: [`campaigns/B/revision/campaign.json`](../campaigns/B/revision/campaign.json).

**Per run** (`results/revision/<campaign>/runs/<id>/`): configuration and installed schedule,
TX capture, RETURN hardware RX capture, TasQueue trace, UPF and NIC counters before and after,
`packets.csv` (one row per probe), `per_session.csv`, `validation.json`.
Runs with any capture-side drop are marked invalid and repeated.

**Analysis**:

```bash
bash campaigns/B/reproduce.sh results/revision/<campaign>
```

## 📈 Campaign A: sweeps and local deadlines

Single-host metrics (hold, cycles per packet, queue occupancy, local deadline misses).

```bash
cd campaigns/A/sweeps
python3 campaign_runner.py check
bash run_paper_campaign.sh                 # calibration + 400 runs -> results/reviewer_campaigns_paper_v4/

cd ../deadline
python3 campaign_runner.py check
bash run_deadline_campaign.sh              # 230 runs -> results/tas_upf_deadline_campaign_v1/

cd ../figures
python3 generate_results_discussion_assets.py --repo-root ../../..   # fig_outputs/, tab_outputs/
```

| Campaign | Matrix (10 repetitions each) |
|---|---|
| sweeps | scheduler modes (40), hyperperiod (40), packet size (50), queue size (40), load (80), K (70), gate allocation (50), traffic model (30) |
| deadline | E2E reference (20), hyperperiod (40), load (80), traffic model (30), K (60); late policy *release*, max_hold = D_c |

Loads are fractions of the calibrated reference `R_eff` (1062.5 Mb/s at 512 B, set by the 1 Gb/s
slice meter). Poisson traffic is approximated by 64 superposed low-rate sources with random phases.
