# TAS-UPF Reviewer Campaigns

Frozen reviewer-response campaigns for branch `tas-upf-rebuild`.

| Campaign | Scientific runs | Failures | Purpose |
|---|---:|---:|---|
| `paper_v4` | 400 | 0 | Scheduler, hyperperiod, packet size, queue size, load, scalability, gate allocation, traffic model |
| `deadline_v1` | 230 | 0 | Deadline/worst-case characterization: E2E reference, hyperperiod, load, traffic model, scalability |

**Total: 630 scientific runs, 0 execution failures.**

Raw outputs remain under `results/` on node-ue and are intentionally excluded from Git.
Each campaign snapshot commits SHA256 manifests, provenance metadata, scripts, logs, and analyses.
Frozen raw archives are also copied to the UPF under `/home/ubuntu/tas-upf-reviewer-artifacts`.
