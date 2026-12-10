#!/usr/bin/env bash
# Control the TasQueue per-packet trace. Run on node-upf.
#
#   bash upf/tas-trace.sh start [capacity] [untagged:0|1]
#   bash upf/tas-trace.sh stop
#   bash upf/tas-trace.sh status
#   bash upf/tas-trace.sh dump <host-output-prefix>
#   bash upf/tas-trace.sh free
#   bash upf/tas-trace.sh snapshot      (trace_status + get_status + get_schedule)
#
# start/stop/dump/free briefly pause the BESS workers (THREAD_UNSAFE module
# commands); use them only between runs. status does not pause workers.
# dump writes on the host: <prefix>.bin (binary trace), <prefix>.bin.sha256,
# <prefix>.dump.json (dump result) and <prefix>.snapshot.json
# (trace_status, get_status and get_schedule taken right after the dump).
# None of these commands changes the scheduler mode or the schedule.

set -euo pipefail

CONTAINER="${BESS_CONTAINER:-bess}"
cmd="${1:-}"
[[ -n "$cmd" ]] || { sed -n '2,17p' "$0"; exit 2; }
shift

bess_py() {
  sudo -n docker exec -i "$CONTAINER" python3 - "$@" <<'PY'
import json, sys
sys.path.insert(0, "/opt/bess")
from google.protobuf import json_format
from pybess.bess import BESS

def to_json(msg):
    try:
        text = json_format.MessageToJson(
            msg, preserving_proto_field_name=True,
            always_print_fields_with_no_presence=True)
    except TypeError:  # protobuf < 5
        text = json_format.MessageToJson(
            msg, preserving_proto_field_name=True,
            including_default_value_fields=True)
    return json.loads(text)

op = sys.argv[1]
b = BESS()
b.connect()
unsafe = {
    "trace_start": "TasQueueCommandTraceStartArg",
    "trace_stop": "EmptyArg",
    "trace_dump": "TasQueueCommandTraceDumpArg",
    "trace_free": "EmptyArg",
}
if op == "trace_start":
    arg = {"capacity": int(sys.argv[2]), "trace_untagged": sys.argv[3] == "1"}
elif op == "trace_dump":
    arg = {"path": sys.argv[2]}
else:
    arg = {}

out = {}
if op in unsafe:
    b.pause_all()
    try:
        out["result"] = to_json(b.run_module_command("tasQueue", op, unsafe[op], arg))
    finally:
        b.resume_all()
elif op == "snapshot":
    for name in ("trace_status", "get_status", "get_schedule"):
        out[name] = to_json(b.run_module_command("tasQueue", name, "EmptyArg", {}))
else:
    out["result"] = to_json(b.run_module_command("tasQueue", op, "EmptyArg", {}))
print(json.dumps(out, indent=2))
PY
}

case "$cmd" in
  start)
    capacity="${1:-1048576}"
    untagged="${2:-0}"
    bess_py trace_start "$capacity" "$untagged"
    ;;
  stop)   bess_py trace_stop ;;
  status) bess_py trace_status ;;
  free)   bess_py trace_free ;;
  snapshot) bess_py snapshot ;;
  dump)
    prefix="${1:?usage: dump <host-output-prefix>}"
    mkdir -p "$(dirname "$prefix")"
    inner="/tmp/tas_trace_$(date -u +%Y%m%dT%H%M%SZ)_$$.bin"
    bess_py trace_dump "$inner" > "$prefix.dump.json"
    sudo -n docker cp "$CONTAINER:$inner" "$prefix.bin"
    sudo -n docker exec "$CONTAINER" rm -f "$inner"
    sudo -n chown "$(id -u):$(id -g)" "$prefix.bin"
    bess_py snapshot > "$prefix.snapshot.json"
    sha256sum "$prefix.bin" | tee "$prefix.bin.sha256"
    cat "$prefix.dump.json"
    ;;
  *) echo "unknown command: $cmd" >&2; exit 2 ;;
esac
