#!/usr/bin/env python3

import os
import time

from trex_stl_lib.api import STLClient
from trex_latency_probe import build_probe_stream, SESSIONS


TX_PORT = 0
RX_PORT = 1
SID = int(os.environ.get("PROBE_SID", "1"))
PPS = 997
TOTAL = 5000


c = STLClient(verbose_level="error")

try:
    c.connect()

    # Reset leaves us with a clean normal STL dataplane.
    c.reset(ports=[TX_PORT, RX_PORT])

    # Explicitly make sure service mode is OFF.
    c.set_service_mode(
        ports=[TX_PORT, RX_PORT],
        enabled=False,
    )

    stream = build_probe_stream(
        SID,
        PPS,
        TOTAL,
    )

    c.add_streams(
        streams=[stream],
        ports=[TX_PORT],
    )

    c.clear_stats(
        ports=[TX_PORT, RX_PORT],
    )
    c.clear_pgid_stats()

    print(
        f"Native-only latency test: "
        f"slice{SID}/QFI{SESSIONS[SID]['qfi']}"
    )
    print("service_mode = OFF")
    print("packet_capture = OFF")
    print()

    c.start(
        ports=[TX_PORT],
        force=True,
    )

    c.wait_on_traffic(
        ports=[TX_PORT],
    )

    time.sleep(0.5)

    stats = c.get_pgid_stats([SID])

    flow = stats.get("flow_stats", {}).get(SID)
    lat_obj = stats.get("latency", {}).get(SID)

    print("===== FLOW STATS =====")
    print(flow)

    print()
    print("===== NATIVE LATENCY =====")

    if not lat_obj:
        print("NO LATENCY STATS")
    else:
        lat = lat_obj.get("latency", {})
        err = lat_obj.get("err_cntrs", {})

        print(
            f"slice{SID}/QFI{SESSIONS[SID]['qfi']}: "
            f"avg={lat.get('average')} us "
            f"min={lat.get('total_min')} us "
            f"max={lat.get('total_max')} us "
            f"jitter={lat.get('jitter')} us "
            f"dropped={err.get('dropped')} "
            f"ooo={err.get('out_of_order')} "
            f"dup={err.get('dup')}"
        )

finally:
    try:
        c.remove_all_streams(
            ports=[TX_PORT]
        )
    except Exception:
        pass

    try:
        c.disconnect()
    except Exception:
        pass
