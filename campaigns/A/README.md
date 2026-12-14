# 📈 Campaign A: parameter sweeps and local deadlines

Two FABRIC sites, gate phase from the processor time-stamp counter. All metrics are measured on
the UPF host (hold, cycles per packet, queue occupancy, local deadline misses) plus TRex latency
markers. Each run lasts 60 s after a 5 s warm-up; 10 repetitions per point.

| Directory | Content |
|---|---|
| [`sweeps/`](sweeps/) | runner, matrix (`campaigns.json`), capacity reference, SHA-256 of the 400 raw runs |
| [`deadline/`](deadline/) | runner, matrix, SHA-256 of the 230 raw runs; late policy *release*, max_hold = D<sub>c</sub> |
| [`trex_workload.py`](trex_workload.py) | TRex profile shared by both runners (CBR, Poisson approximation, ON/OFF) |
| [`figures/`](figures/) | generator and its outputs: `fig_outputs/*.pdf`, `tab_outputs/*.csv` |

| Sweep | Points | Load (× R<sub>eff</sub>) |
|---|---|---|
| scheduler modes | passthrough, drain, strict, TAS | 0.50 |
| hyperperiod | T = 200, 500, 1000, 2000 µs | 0.50 |
| packet size | 128, 256, 512, 1024, 1500 B | 0.50 |
| queue size | 64, 256, 1024, 4096 | 0.90 |
| load | ρ = 0.10 … 1.25 | — |
| classes | K = 1 … 63, T = 2016 µs | 0.50 |
| gate allocation | equal; 50/30/20 and 70/20/10 (gates and traffic, or traffic only) | 0.75 |
| traffic model | CBR, Poisson (64 sources), ON/OFF 20/20 ms | 0.50 |

R<sub>eff</sub> = 1062.5 Mb/s: highest passthrough rate at 512 B with ≤ 0.1 % loss, set by the 1 Gb/s slice meter.

The raw run directories were not retained; `RAW_FILES_SHA256.txt` lists their files and checksums.
Run commands: [docs/campaigns.md](../../docs/campaigns.md#-campaign-a-sweeps-and-local-deadlines).
