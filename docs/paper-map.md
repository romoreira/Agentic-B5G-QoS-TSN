# 📑 Paper map

Where every table and figure of the paper comes from. Campaign B outputs are in
`results/revision/revision_20261211T200238Z/analysis/` after `bash campaigns/B/reproduce.sh`;
Campaign A outputs are in [`campaigns/A/figures/`](../campaigns/A/figures/).

## Tables

| Paper | Content | Source |
|---|---|---|
| Table 1 | related work | — |
| Table 2 | calendar ↔ NW-TT port management | — |
| Table 3 | campaigns | [`campaigns/B/revision/campaign.json`](../campaigns/B/revision/campaign.json), [`docs/campaigns.md`](campaigns.md) |
| Table 4 | operating modes, Campaign A | `campaigns/A/figures/tab_outputs/table01_scheduler_summary.csv` |
| Table 5 | receiver conformance | `summary.md` § B1 · `tables/B1_conformance.csv` · unmodified UPF: § B6 |
| Table 6 | receiver-only reference (C\*, H\*, ΔC, ΔH, δ<sub>sw</sub>) | `summary.md` § B1 (optimal reference, late phase) |
| Table 7 | per-worker capacity | `summary.md` § B4 · `tables/B4_capacity.csv` |
| Table 8 | phase-locked source with PDV (emulation) | `summary_extra.md` · `tables/pdv_emulation.csv` |
| Table 9 | local deadlines vs load | `campaigns/A/figures/tab_outputs/table02_deadline_operating_envelope.csv` |
| Table 10 | statistical tests, Campaign A | `campaigns/A/figures/tab_outputs/table03_statistical_tests.csv` (Spearman p-values recomputed by exact permutation over configuration means) |
| Table 11 | critical traffic under congestion | `summary.md` § B3 and § B6 · `tables/B3_industrial*.csv` |

## Figures

| Paper | Content | File |
|---|---|---|
| Fig. 1–3 | problem, mechanism, modes | illustrations |
| Fig. 4 | (a) latency (b) cycles per packet, Campaign A | `fig_outputs/fig01_scheduler_latency_ci.pdf`, `fig02_scheduler_overhead_grayscale.pdf` |
| Fig. 5 | (a, b) conformance and C(θ) · (c) hold CDF | `figures/fig_conformance_theta.pdf` · `figures/B1_hold_cdf.pdf` |
| Fig. 6 | capacity vs offered rate | `figures/B4_capacity_loss_vs_rate.pdf` |
| Fig. 7 | (a) hold vs 2T/9 (b) latency decomposition | `fig_outputs/fig03_hyperperiod_parity.pdf`, `fig04_cross_layer_latency_decomposition.pdf` |
| Fig. 8 | hold by gate allocation | `fig_outputs/fig10_gate_allocation_heatmap.pdf` |
| Fig. 9 | (a) hold vs arrival phase (b) PDV emulation | `figures/fig_phase_map_pdv.pdf` |
| Fig. 10 | (a) frame size (b) queue size | `fig_outputs/fig05_packet_size_hold_boxplot.pdf`, `fig06_queue_size_threshold.pdf` |
| Fig. 11 | (a) load (b) cycle frequency | `fig_outputs/fig07_load_operating_region.pdf`, `fig11_deadline_cycle_frequency.pdf` |
| Fig. 12 | (a) conformance at 18 points (b) gap error | `figures/B2_operating_points.pdf` · `summary.md` § B2 (gap columns) |
| Fig. 13 | (a) traffic model (b) number of classes | `fig_outputs/fig08_traffic_model_robustness.pdf`, `fig09_scalability_cost_deadline.pdf` |
| Fig. 14 | best effort (a) 1 Gb/s (b) 100 Gb/s meter | `figures/B7_best_effort.pdf`, `figures/B7b_best_effort_nopol.pdf` |
| Fig. 15 | critical-class failures | `figures/B3_industrial.pdf` |

## Numbers in the text

| Quantity | Source |
|---|---|
| 29,706 / 30,000 probes in-window, misses released inside the window | `summary.md` § B1 (late phase) |
| δ<sub>sw</sub> median 0.24 µs, p99 4.89 µs; in-window hold 0.74 µs | `summary_extra.md` (phase map) |
| C(θ) peak 0.997 at θ = 6 µs, band [−11, 7] µs | `summary_extra.md` (C(θ)) · `tables/C_theta.csv` |
| QFI 1 hold 403 ± 105 µs vs 383 µs | `summary_extra.md` · `tables/b3_qfi1_hold.csv` |
| losses before TasQueue, slice-meter red packets | `summary.md` § B3 (loss location, policer) |
