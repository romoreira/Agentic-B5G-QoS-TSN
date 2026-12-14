# 💾 Data

The measurement data and container images are archived on Zenodo:
[doi.org/ZENODO_DATA_DOI](https://doi.org/ZENODO_DATA_DOI).

| Zenodo file | Content |
|---|---|
| `tas-upf-campaignB-revision_20261211T131031Z.tar.zst` | Campaign B main run (B1, B2, B6, first pass of B3, B4, B7) |
| `tas-upf-campaignB-revision_20261211T200238Z.tar.zst` | Campaign B rerun (B3, B4, B7, B7b) and its `analysis/` |
| `moreirar_upf-*.tar.zst`, `moreirar_pfcpsim_patched.tar.zst` | `docker save` of the four images in [`docker-images.env`](../docker-images.env) |
| `SHA256SUMS`, `SHA256SUMS-images` | checksums of the data and image archives |

Each run directory holds `config.json`, the installed schedule, UPF and NIC counters before and
after the run, the TasQueue trace, `packets.csv` (one row per probe: `tx_ns`, `q_ns`, `r_ns`,
`rx_ns`, phases, fate) and `per_session.csv`. Packet captures are not included: their
timestamps are already in `packets.csv`.

| Script | Where | Purpose |
|---|---|---|
| [`fetch.sh`](fetch.sh) | anywhere | download, verify and unpack into `results/revision/` |
| [`pack_dataset.sh`](pack_dataset.sh) | node-ue | build the Campaign B archives |
| [`pack_images.sh`](pack_images.sh) | node-upf, node-ue | build the image archives, print digests |

Load an archived image: `zstd -dc <file>.tar.zst | sudo docker load`.
