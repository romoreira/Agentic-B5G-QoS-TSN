FROM moreirar/upf-bess:2.4.4-slice-metrics-mlx5

COPY bessd /bin/bessd
COPY module_msg_pb2.py /opt/bess/pybess/builtin_pb/module_msg_pb2.py
COPY up4.bess /opt/bess/bessctl/conf/up4.bess

RUN chmod 755 /bin/bessd
