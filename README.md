# ⏱️ TAS-UPF — Software Time-Aware Scheduling at the 5G UPF Egress

[![Code DOI](https://zenodo.org/badge/DOI/ZENODO_SOFTWARE_DOI.svg)](https://doi.org/ZENODO_SOFTWARE_DOI)
[![Data DOI](https://zenodo.org/badge/DOI/ZENODO_DATA_DOI.svg)](https://doi.org/ZENODO_DATA_DOI)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/docker-moreirar%2Fupf--bess-2496ED?logo=docker&logoColor=white)](https://hub.docker.com/r/moreirar/upf-bess)
[![Testbed](https://img.shields.io/badge/testbed-FABRIC-5c2d91)](https://fabric-testbed.net)

TAS-UPF adds a class-aware time-aware gate to the N6 egress of the OMEC BESS-based UPF.
After PDR/QER/FAR processing, each QoS flow (QFI) is released only during its window of a
PTP-synchronized cycle. This repository contains the scheduler, the testbed automation, the
campaign runners and the analysis behind every table and figure of the paper.

> R. Moreira, T. C. M. B. Carvalho, J. S. B. Martins, L. F. Rodrigues Moreira, F. de Oliveira Silva.
> *Software Time-Aware Scheduling at the UPF Egress for Time-Sensitive Mobile Services.* Computer Communications.

```
TRex (node-ue) ──N3 GTP-U──▶ UPF: PDR → QER → FAR → [TasQueue gate] ──N6──▶ receiver (node-ue, NIC HW timestamps)
```

---

## 🗺️ Choose a path

| | Path | Needs | Time |
|---|---|---|---|
| 📊 | [**Reproduce the tables and figures**](docs/reproduce.md) from the archived data | Linux or macOS, Python ≥ 3.10 | ~15 min |
| 🧪 | [**Run the experiments**](docs/testbed.md) on a two-node FABRIC slice | FABRIC project, 2 VMs with ConnectX-6 | ~1 day |

📑 [**Paper map**](docs/paper-map.md): each table and figure → script → data file.

---

## ⚡ Quick start (📊)

```bash
git clone https://github.com/romoreira/Agentic-B5G-QoS-TSN.git && cd Agentic-B5G-QoS-TSN
python3 -m pip install -r requirements.txt
bash data/fetch.sh            # Campaign B data from Zenodo, SHA-256 checked
bash campaigns/B/reproduce.sh # tables and figures -> results/revision/*/analysis/
```

## 🧪 Experiment in five steps

| Step | Where | Command | Guide |
|---|---|---|---|
| 1️⃣ Slice | FABRIC Jupyter | `python fabric/create_ptp_slice.py create` / `export --upload` | [testbed §1](docs/testbed.md#1-reserve-the-fabric-slice) |
| 2️⃣ Clock | both VMs | `phc2sys` from the KVM PTP clock | [testbed §2](docs/testbed.md#2-synchronize-the-clocks) |
| 3️⃣ UPF | node-upf | `bash upf/deploy-profile.sh tas` | [testbed §3](docs/testbed.md#3-start-the-upf) |
| 4️⃣ UE + TRex | node-ue | `bash prepare-ue.sh` · `bash setup-trex-v3.08.sh` | [testbed §4–5](docs/testbed.md#4-create-the-pfcp-sessions) |
| 5️⃣ Campaign | node-ue | `bash campaigns/B/revision/run_campaign.sh start` | [campaigns](docs/campaigns.md) |

## 📦 Layout

| Path | Content |
|---|---|
| [`upf/bess-custom/`](upf/bess-custom/) | 🧩 `TasQueue` BESS module (C++), probe parser, trace format, protobuf |
| [`upf/image-tas/`](upf/image-tas/) | 🐳 runtime image overlay and `up4.bess` pipeline |
| [`upf/pfcp-agent/`](upf/pfcp-agent/) | 🔧 PFCP agent patch (per-slice telemetry) on pinned upstream |
| [`upf/`](upf/) | 🚀 deploy profiles, mode control (`passthrough · drain · strict · tas`), trace control |
| [`pfcpsim-trex-lab/`](pfcpsim-trex-lab/) | 📡 PFCP sessions (pfcpsim) and TRex traffic profiles |
| [`fabric/`](fabric/) | 🌐 slice creation, topology export, probe capture, TRex realtime patch |
| [`campaigns/A/`](campaigns/A/) | 📈 Campaign A: parameter sweeps and local deadlines |
| [`campaigns/B/`](campaigns/B/) | 🎯 Campaign B: synchronized receiver conformance, capacity, congestion |
| [`data/`](data/) | 💾 dataset download and packaging |
| [`docs/`](docs/) | 📚 guides |

## 🐳 Images

| Role | Image |
|---|---|
| UPF data plane with TasQueue | `moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5` |
| Unmodified UPF (control) | `moreirar/upf-bess:2.4.4-slice-metrics-mlx5` |
| PFCP agent | `moreirar/upf-pfcp:2.4.4-tas-slice-metrics` |
| PFCP simulator | `moreirar/pfcpsim:patched` |

Digests: [`docker-images.env`](docker-images.env). Image archives are also in the Zenodo dataset.

## 📝 Cite · ⚖️ License

Citation metadata: [`CITATION.cff`](CITATION.cff). Code under [Apache-2.0](LICENSE); third-party components in [`NOTICE`](NOTICE).
