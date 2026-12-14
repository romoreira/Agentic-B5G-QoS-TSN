# 🐳 TasQueue runtime image

`moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5` = the MLX5 BESS-UPF base image +
a `bessd` compiled with [`upf/bess-custom/`](../bess-custom/) + the matching Python protobuf
module + the [`up4.bess`](up4.bess) pipeline with TasQueue after `executeFAR`.

## Build

```bash
# 1. BESS sources with the TasQueue overlay
git clone https://github.com/omec-project/bess.git ~/bess-tas-build && cd ~/bess-tas-build
git checkout ca50cc59642b4af6a92d79804a9cfb4af69784e6
R=~/Agentic-B5G-QoS-TSN/upf/bess-custom
cp $R/core/modules/{tas_queue.cc,tas_queue.h,tas_probe.h,tas_trace_format.h,qos.cc,qos.h} core/modules/
cp $R/protobuf/module_msg.proto protobuf/
sudo docker build --network host -f env/Dockerfile --target bess-build -t tas-upf-bess-build .

# 2. Extract bessd and the protobuf module
cd ~/Agentic-B5G-QoS-TSN/upf/image-tas
cid=$(sudo docker create tas-upf-bess-build)
sudo docker cp "$cid:/bin/bessd" bessd
sudo docker cp "$cid:/opt/bess/pybess/builtin_pb/module_msg_pb2.py" module_msg_pb2.py
sudo docker rm "$cid"

# 3. Runtime image
sudo docker build -t moreirar/upf-bess:2.4.4-tas-ptp-realtime-v3-trace-mlx5 .
```

`bessd` (~100 MB) is not versioned; the published image and its `docker save` archive in the
Zenodo dataset are the reference binaries.
