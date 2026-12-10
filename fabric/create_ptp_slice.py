#!/usr/bin/env python3
"""Create or export the two-node FABRIC TAS-UPF PTP topology.

Run this program in the FABRIC Jupyter environment, not inside either VM.
Creation and export are separate so an asynchronous reservation can settle.
"""

import argparse
from pathlib import Path
import shlex

from fabrictestbed_extensions.fablib.fablib import FablibManager


NETWORKS = ("n3", "n6-return", "ctrl")
NODES = ("node-upf", "node-ue")


def create(fablib, args):
    slice_ = fablib.new_slice(name=args.name)
    ports = {}
    for name, host in (("node-upf", args.upf_host), ("node-ue", args.ue_host)):
        node = slice_.add_node(
            name=name, site=args.site, host=host,
            cores=args.cores, ram=args.ram, disk=args.disk,
            image="default_ubuntu_22",
        )
        cx6 = node.add_component(model="NIC_ConnectX_6", name="cx6")
        data = sorted(cx6.get_interfaces(), key=lambda interface: interface.get_name())
        if len(data) != 2:
            raise RuntimeError(f"Expected two ConnectX-6 ports on {name}; got {len(data)}")
        ctrl = node.add_component(model="NIC_Basic", name="ctrl")
        ports[name] = (*data, ctrl.get_interfaces()[0])

    for index, network in enumerate(NETWORKS):
        interfaces = [ports[name][index] for name in NODES]
        slice_.add_l2network(name=network, type="L2Bridge", interfaces=interfaces)
        print(network, *(interface.get_name() for interface in interfaces))

    slice_.submit(wait=False)
    print(f"Submitted {slice_.get_name()} ({slice_.get_slice_id()}); run export after StableOK")


def linux_interfaces(node):
    command = (
        'for p in /sys/class/net/*/address; do '
        '[ -r "$p" ] || continue; '
        'printf "%s %s\\n" "$(basename "$(dirname "$p")")" "$(cat "$p")"; '
        'done'
    )
    stdout, stderr = node.execute(command, quiet=True)
    if stderr:
        print(f"{node.get_name()}: {stderr.strip()}")
    result = {}
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) == 2:
            result[parts[1].lower()] = parts[0]
    return result


def export(fablib, args):
    slice_ = fablib.get_slice(name=args.name)
    slice_.update()
    state = slice_.get_state()
    if state != "StableOK":
        raise RuntimeError(f"Slice {args.name} is {state}; export requires StableOK")

    nodes = {name: slice_.get_node(name=name) for name in NODES}
    links = {}
    for network in slice_.get_networks():
        if network.get_name() not in NETWORKS:
            continue
        by_node = {iface.get_node().get_name(): iface for iface in network.get_interfaces()}
        if set(by_node) != set(NODES):
            raise RuntimeError(f"Unexpected endpoints in {network.get_name()}: {sorted(by_node)}")
        links[network.get_name()] = by_node
    if set(links) != set(NETWORKS):
        raise RuntimeError(f"Expected {NETWORKS}; found {sorted(links)}")

    names = {name: linux_interfaces(node) for name, node in nodes.items()}
    values = {
        "FABRIC_SLICE_NAME": args.name,
        "UE_SITE": nodes["node-ue"].get_site(),
        "UPF_SITE": nodes["node-upf"].get_site(),
        "UE_MGMT_IP": nodes["node-ue"].get_management_ip(),
        "UPF_MGMT_IP": nodes["node-upf"].get_management_ip(),
    }
    for name, prefix, ip in (
        ("node-ue", "UE", {"N3": "10.10.10.2", "RET": "10.20.20.2", "CTRL": "10.30.30.2"}),
        ("node-upf", "UPF", {"N3": "10.10.10.1", "RET": "10.20.20.1", "CTRL": "10.30.30.1"}),
    ):
        for port, network in (("N3", "n3"), ("RET", "n6-return"), ("CTRL", "ctrl")):
            mac = links[network][name].get_mac().lower()
            interface = names[name].get(mac)
            if not interface or interface == "enp3s0":
                raise RuntimeError(f"Cannot safely match {name} {network} MAC {mac} to a Linux interface")
            values[f"{prefix}_{port}_CIDR"] = f"{ip[port]}/24"
            values[f"{prefix}_{port}_IP"] = ip[port]
            values[f"{prefix}_{port}_IFACE"] = interface
            values[f"{prefix}_{port}_MAC"] = mac
        values[f"{prefix}_DATA_MODEL"] = "NIC_ConnectX_6"
    for port, network in (("N3", "n3"), ("RETURN", "n6-return"), ("CTRL", "ctrl")):
        values[f"NETWORK_{port}_TYPE"] = "L2Bridge"

    output = Path(args.output).expanduser().resolve()
    output.write_text("# Generated from a StableOK FABRIC slice; do not commit VM-specific MACs.\n" +
                      "".join(f"{key}={shlex.quote(str(value))}\n" for key, value in values.items()))
    print(f"Wrote {output}")
    for name in NODES:
        print(name, *(f"{p}={values[('UE' if name == 'node-ue' else 'UPF') + '_' + p + '_IFACE']}" for p in ("N3", "RET", "CTRL")))
    if args.upload:
        for name, node in nodes.items():
            node.upload_file(str(output), "/home/ubuntu/fabric-topology.env")
            print(f"Uploaded to {name}:/home/ubuntu/fabric-topology.env")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "export"))
    parser.add_argument("--name", default="tas-upf-ptp-cern")
    parser.add_argument("--site", default="CERN")
    parser.add_argument("--upf-host", default="cern-w4.fabric-testbed.net")
    parser.add_argument("--ue-host", default="cern-w3.fabric-testbed.net")
    parser.add_argument("--cores", type=int, default=8)
    parser.add_argument("--ram", type=int, default=16)
    parser.add_argument("--disk", type=int, default=80)
    parser.add_argument("--output", default="fabric-topology.env")
    parser.add_argument("--upload", action="store_true", help="Upload the generated topology to both VMs")
    args = parser.parse_args()
    fablib = FablibManager()
    if args.action == "create":
        create(fablib, args)
    else:
        export(fablib, args)


if __name__ == "__main__":
    main()
