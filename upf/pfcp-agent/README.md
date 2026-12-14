# PFCP agent with per-slice telemetry

`moreirar/upf-pfcp:2.4.4-tas-slice-metrics` is the OMEC `pfcpiface` with per-slice
packet, byte and drop counters, and protobuf bindings that include the TasQueue
messages.

| | |
|---|---|
| Upstream | https://github.com/omec-project/upf |
| Pinned commit | `561ce402454e715ceebf426c5e91074d0859606a` |
| Patch | [`0001-per-slice-telemetry.patch`](0001-per-slice-telemetry.patch) (`pfcpiface/bess.go`, `pfcpiface/telemetry.go`, `pfcpiface/bess_pb/module_msg.pb.go`) |

```bash
git clone https://github.com/omec-project/upf.git && cd upf
git checkout 561ce402454e715ceebf426c5e91074d0859606a
git apply /path/to/upf/pfcp-agent/0001-per-slice-telemetry.patch
make docker-build DOCKER_TARGETS=pfcp
```

The BESS pipeline (`up4.bess`) used with this agent is in [`../image-tas/up4.bess`](../image-tas/up4.bess).
`upf/setup-upf.sh` clones the same upstream commit at deploy time for `route_control.py`.
