"""Runs INSIDE the bess container (python3 - OP 'JSON' < upf_ctl.py).

Operations (stdout: one JSON object on the last line):
  snapshot                 counters for loss accounting and CPU:
                           every Sink input (pkts), every port inc/out
                           (packets, dropped, bytes), every TC (count,
                           cycles, packets, bits), TasQueue status,
                           schedule and trace status when present.
  configure {schedule, mode}   set_schedule + set_mode (workers paused)
  reset_stats              TasQueue reset_stats (workers paused)
  trace_start {capacity, trace_untagged}
  trace_stop
  trace_dump {path}        path must be under /tmp/
The stock pipeline has no tasQueue: TAS fields are then null.
"""

import json
import sys
import time

sys.path.insert(0, "/opt/bess")
from google.protobuf import json_format  # noqa: E402
from pybess.bess import BESS  # noqa: E402

MODE = {"passthrough": 0, "drain": 1, "strict": 2, "tas": 3}


def as_dict(msg):
    try:
        return json_format.MessageToDict(
            msg, preserving_proto_field_name=True,
            always_print_fields_with_no_presence=True)
    except TypeError:
        return json_format.MessageToDict(
            msg, preserving_proto_field_name=True,
            including_default_value_fields=True)


def has_tas(b):
    return any(m.name == "tasQueue" for m in b.list_modules().modules)


def tas_cmd(b, cmd, arg_type="EmptyArg", arg=None, unsafe=False):
    if unsafe:
        b.pause_all()
    try:
        return as_dict(b.run_module_command("tasQueue", cmd, arg_type, arg or {}))
    finally:
        if unsafe:
            b.resume_all()


def snapshot(b):
    out = {"realtime_ns": time.time_ns(), "sinks": {}, "ports": {}, "tcs": {}, "qos_gates": {}}
    for m in b.list_modules().modules:
        if m.mclass == "Sink":
            info = b.get_module_info(m.name)
            out["sinks"][m.name] = sum(int(g.pkts) for g in info.igates)
        elif m.mclass == "Qos":
            # meter colours: 1 green, 2 yellow, 3 red, 4 fail, 5 status drop, 6 unmetered
            info = b.get_module_info(m.name)
            out["qos_gates"][m.name] = {str(g.ogate): int(g.pkts) for g in info.ogates}
    for p in b.list_ports().ports:
        st = b.get_port_stats(p.name)
        out["ports"][p.name] = {
            "inc_packets": int(st.inc.packets), "inc_dropped": int(st.inc.dropped),
            "inc_bytes": int(st.inc.bytes),
            "out_packets": int(st.out.packets), "out_dropped": int(st.out.dropped),
            "out_bytes": int(st.out.bytes),
        }
    for tc in b.list_tcs().classes_status:
        name = getattr(tc, "class").name
        try:
            st = b.get_tc_stats(name)
            out["tcs"][name] = {"count": int(st.count), "cycles": int(st.cycles),
                                "packets": int(st.packets), "bits": int(st.bits),
                                "timestamp": float(st.timestamp)}
        except Exception as exc:  # noqa: BLE001
            out["tcs"][name] = {"error": str(exc)}
    if has_tas(b):
        out["tas_status"] = tas_cmd(b, "get_status")
        out["get_schedule"] = tas_cmd(b, "get_schedule")
        out["trace_status"] = tas_cmd(b, "trace_status")
    else:
        out["tas_status"] = out["get_schedule"] = out["trace_status"] = None
    return out


def main():
    op = sys.argv[1]
    arg = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    b = BESS()
    b.connect()
    if op == "snapshot":
        res = snapshot(b)
    elif op == "configure":
        b.pause_all()
        try:
            b.run_module_command("tasQueue", "set_schedule",
                                 "TasQueueCommandSetScheduleArg", arg["schedule"])
            b.run_module_command("tasQueue", "set_mode", "TasQueueCommandSetModeArg",
                                 {"mode": MODE[arg["mode"]]})
            b.run_module_command("tasQueue", "reset_stats", "EmptyArg", {})
        finally:
            b.resume_all()
        res = {"get_schedule": tas_cmd(b, "get_schedule"),
               "tas_status": tas_cmd(b, "get_status")}
    elif op == "reset_stats":
        res = tas_cmd(b, "reset_stats", unsafe=True)
    elif op == "trace_start":
        res = tas_cmd(b, "trace_start", "TasQueueCommandTraceStartArg",
                      {"capacity": int(arg.get("capacity", 0)),
                       "trace_untagged": bool(arg.get("trace_untagged", False))},
                      unsafe=True)
    elif op == "trace_stop":
        res = tas_cmd(b, "trace_stop", unsafe=True)
    elif op == "trace_dump":
        res = tas_cmd(b, "trace_dump", "TasQueueCommandTraceDumpArg",
                      {"path": arg["path"]}, unsafe=True)
    else:
        raise SystemExit(f"unknown op {op}")
    print(json.dumps(res))


if __name__ == "__main__":
    main()
