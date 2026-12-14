# 📊 Reproduce the tables and figures

No testbed needed. Campaign B is regenerated from the archived per-probe records;
Campaign A tables and figures are versioned in the repository.

## 1. Get the code and the data

```bash
git clone https://github.com/romoreira/Agentic-B5G-QoS-TSN.git && cd Agentic-B5G-QoS-TSN
python3 -m pip install -r requirements.txt     # matplotlib, numpy, pandas
bash data/fetch.sh                             # needs curl and zstd
```

`fetch.sh` downloads two archives from the [Zenodo dataset](https://doi.org/ZENODO_DATA_DOI),
checks their SHA-256 and unpacks them into `results/revision/`:

| Archive | Content |
|---|---|
| `revision_20261211T131031Z` | main run: B1, B2, B6 and first passes of B3, B4, B7 (1032 runs) |
| `revision_20261211T200238Z` | rerun with slice-meter counters and the rate-grid capacity test: B3, B4, B7, B7b (232 runs) |

## 2. Regenerate Campaign B

```bash
bash campaigns/B/reproduce.sh
```

Output in `results/revision/revision_20261211T200238Z/analysis/`:

| File | Content |
|---|---|
| `summary.md`, `summary_extra.md` | every number quoted in the paper, per block |
| `tables/*.csv`, `tables/*.tex` | tables |
| `figures/*.pdf` | figures |

A block is read from the last directory that contains it, so the rerun supersedes the first
pass of B3, B4 and B7. The phase-locked PDV emulation draws 200 000 packets per class and σ
(`N_EMU` overrides it).

## 3. Campaign A

Tables and figures are in [`campaigns/A/figures/`](../campaigns/A/figures/)
(`tab_outputs/*.csv`, `fig_outputs/*.pdf`). The raw run directories were not retained;
their file list and SHA-256 are in `campaigns/A/*/RAW_FILES_SHA256.txt`. A new Campaign A run
on the testbed ([campaigns](campaigns.md)) regenerates them with
`campaigns/A/figures/generate_results_discussion_assets.py`.

## 4. Check the analysis code without data

```bash
python3 campaigns/B/revision/tests/test_analyze_synthetic.py   # synthetic campaign, all blocks
python3 campaigns/B/probe_trace/tests/test_end_to_end.py       # probe -> trace -> join (needs g++, scapy)
python3 campaigns/B/revision/tests/test_revision_offline.py     # campaign matrix and workloads
```

Next: [paper map](paper-map.md).
