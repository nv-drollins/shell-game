#!/usr/bin/env python3

#
# SPDX-FileCopyrightText: Copyright (c) 1993-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

import argparse
import json
import socket
import struct
import threading
import time
import os
from collections import defaultdict

# Interfaces used for DISCOVERY (L2 broadcasts)
DISCOVERY_INTERFACES = ["enp1s0f0np0", "enp1s0f1np1"]

# Map discovery interfaces -> interfaces where we actually want to configure IPs
# Order matters: index 0 = lower host, index 1 = higher host (per node, per link)
DISCOVERY_TO_CONFIG_IFACES = {
    "enp1s0f0np0": ["enp1s0f0np0", "enP2p1s0f0np0"],
    "enp1s0f1np1": ["enp1s0f1np1", "enP2p1s0f1np1"],
}

# For switch mode, map discovery iface -> stable link index
SWITCH_IFACE_INDEX = {
    "enp1s0f0np0": 0,
    "enp1s0f1np1": 1,
}

# All interfaces that should appear in generated netplan (discovery + config)
ALL_INTERFACES = sorted(
    set(DISCOVERY_INTERFACES) | {iface for lst in DISCOVERY_TO_CONFIG_IFACES.values() for iface in lst}
)

ETHERTYPE = 0x88B5  # custom EtherType

# Discovery payload magic
DISCOVERY_MAGIC = b"TOPO_DISCOVER_2NODE_V2"
LISTEN_SECONDS = 20.0
SEND_INTERVAL = 0.5

# Primary mode settings
DEFAULT_PRIMARY_PORT = 9999
REPORT_TIMEOUT = 30  # seconds to wait for all nodes to report

# ---------- Cluster fabric addressing ----------
#
# The cluster fabric (CX7 200GbE) uses 192.168.<third_octet>.0/24 subnets.
# Upstream NVIDIA defaults this to third octet 0, which allocates
# 192.168.0.0/24 .. 192.168.5.0/24 for a 3-node ring. That collides with
# common copper/management LANs such as 192.168.0.0/24 and 192.168.1.0/24.
#
# DEFAULT_BASE_OCTET shifts the whole block upward so a 3-node ring uses
# 192.168.10.0/24 .. 192.168.15.0/24, well clear of typical home/office LANs.
# Override at runtime with --base-octet.
DEFAULT_BASE_OCTET = 10

# A 3-node ring consumes 6 subnets (3 links x 2 subnets per link); switch and
# 2-node modes consume fewer. Cap so base + span never exceeds octet range.
MAX_SUBNET_SPAN = 6


def get_mac(iface: str) -> str:
    """Return MAC address string (lowercase) for the given interface."""
    path = f"/sys/class/net/{iface}/address"
    with open(path, "r") as f:
        return f.read().strip().lower()


def mac_str_to_bytes(mac_str: str) -> bytes:
    return bytes.fromhex(mac_str.replace(":", ""))


def mac_bytes_to_str(mac: bytes) -> str:
    return ":".join(f"{b:02x}" for b in mac)


def iface_link_up(iface: str) -> bool:
    """Check carrier == 1."""
    carrier_path = f"/sys/class/net/{iface}/carrier"
    try:
        with open(carrier_path, "r") as f:
            return f.read().strip() == "1"
    except FileNotFoundError:
        return False
    except Exception:
        return False


def create_socket(iface: str) -> socket.socket:
    """Create and bind raw AF_PACKET socket on given interface."""
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETHERTYPE))
    sock.bind((iface, 0))
    sock.settimeout(0.5)
    return sock


def get_local_machine_id() -> str:
    """
    Machine ID = lowest MAC across all DISCOVERY_INTERFACES that exist.
    This is used as a stable, machine-wide identifier.
    """
    macs = []
    for iface in DISCOVERY_INTERFACES:
        path = f"/sys/class/net/{iface}/address"
        if not os.path.exists(path):
            continue
        try:
            macs.append(get_mac(iface))
        except Exception:
            continue

    if not macs:
        raise RuntimeError("No MACs found on configured DISCOVERY_INTERFACES")

    return sorted(macs)[0]  # lowest MAC string


def sender_thread(iface: str, stop_event: threading.Event, machine_id_str: str):
    """
    Periodically send discovery frames on the given interface.

    Frame layout:
      dst_mac      (6)  = ff:ff:ff:ff:ff:ff
      src_mac      (6)  = this interface MAC
      ethertype    (2)  = 0x88B5
      payload:
        machine_id (6)  = lowest MAC of this machine
        magic      (N)  = DISCOVERY_MAGIC (padded by NIC/kernel)
    """
    try:
        src_mac_str = get_mac(iface)
        src_mac = mac_str_to_bytes(src_mac_str)
        machine_id_bytes = mac_str_to_bytes(machine_id_str)
        sock = create_socket(iface)
    except Exception as e:
        print(f"[{iface}] Sender error: {e}")
        return

    dst_mac = b"\xff\xff\xff\xff\xff\xff"
    ethertype_bytes = struct.pack("!H", ETHERTYPE)

    payload = machine_id_bytes + DISCOVERY_MAGIC
    frame = dst_mac + src_mac + ethertype_bytes + payload

    print(f"[{iface}] Sender started (local MAC {src_mac_str}, machine_id {machine_id_str})")
    try:
        while not stop_event.is_set():
            try:
                sock.send(frame)
            except Exception as e:
                print(f"[{iface}] Send error: {e}")
                break
            time.sleep(SEND_INTERVAL)
    finally:
        sock.close()
        print(f"[{iface}] Sender stopped")


def listener_thread(iface: str,
                    stop_event: threading.Event,
                    local_mac: str,
                    local_machine_id: str,
                    neighbors_info: dict):
    """
    Listen for discovery frames and record neighbor machine and NIC info.

    neighbors_info[iface] will contain entries:
      (neighbor_machine_id_str, neighbor_nic_mac_str)
    """
    try:
        sock = create_socket(iface)
    except Exception as e:
        print(f"[{iface}] Listener error: {e}")
        return

    local_mac_bytes = mac_str_to_bytes(local_mac)

    print(f"[{iface}] Listener started (local MAC {local_mac}, machine_id {local_machine_id})")
    try:
        while not stop_event.is_set():
            try:
                frame, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except Exception as e:
                print(f"[{iface}] Recv error: {e}")
                break

            if len(frame) < 14 + 6 + len(DISCOVERY_MAGIC):
                continue

            src_mac = frame[6:12]
            ethertype = struct.unpack("!H", frame[12:14])[0]
            payload = frame[14:]

            if ethertype != ETHERTYPE:
                continue

            # payload: machine_id(6) + magic
            machine_id_bytes = payload[:6]
            magic = payload[6:]

            if not magic.startswith(DISCOVERY_MAGIC):
                continue

            src_mac_str = mac_bytes_to_str(src_mac)
            machine_id_str = mac_bytes_to_str(machine_id_bytes)

            # Ignore our own frames (by src NIC MAC)
            if src_mac == local_mac_bytes:
                print(f"[{iface}] Saw our own DISCOVER from {src_mac_str}, ignoring")
                continue

            print(f"[{iface}] Saw DISCOVER from neighbor NIC {src_mac_str}, "
                  f"neighbor machine_id {machine_id_str}")
            neighbors_info[iface].add((machine_id_str, src_mac_str))
    finally:
        sock.close()
        print(f"[{iface}] Listener stopped")


def build_netplan_yaml(iface_to_ip: dict) -> str:
    """
    Return the netplan YAML as a string.

    Only explicitly selected fabric interfaces are configured.
    Unused fabric ports and every management interface are untouched.
    """
    lines = [
        "network:",
        "  version: 2",
        "  ethernets:",
    ]
    for iface in sorted(iface_to_ip):
        if iface not in ALL_INTERFACES:
            raise ValueError(f'Not a CX7 interface: {iface}')
        lines.append(f"    {iface}:")
        lines.append("      dhcp4: false")
        if iface in iface_to_ip:
            ip_cidr = iface_to_ip[iface]
            lines.append("      addresses:")
            lines.append(f"        - {ip_cidr}")
    lines.append("")
    return "\n".join(lines)


def mac_str_to_int(mac_str: str) -> int:
    return int(mac_str.replace(":", ""), 16)


# ---------- IP assignment helpers ----------

def ip_for_2node_link(link_index: int, node_id: int, local_index_in_pair: int,
                      base_octet: int = DEFAULT_BASE_OCTET) -> str:
    """
    /24 scheme with 4 hosts per link (2 per node).

    For each link_index:
      network = 192.168.(base_octet + link_index).0/24
      hosts .1 .. .4 used for the two nodes (2 endpoints each).

    Node 1:
      local_index_in_pair = 0 -> .1
      local_index_in_pair = 1 -> .2

    Node 2:
      local_index_in_pair = 0 -> .3
      local_index_in_pair = 1 -> .4

    With the default base_octet of 10, link 0 is 192.168.10.0/24.
    """
    host = 1 + (0 if node_id == 1 else 2) + local_index_in_pair
    return f"192.168.{base_octet + link_index}.{host}/24"

def ip_for_3node_ring_link(link_index: int, node_id: int, local_index_in_pair: int,
                           base_octet: int = DEFAULT_BASE_OCTET) -> str:
    """
    /24 scheme for 3-node ring topology.

    For each node_id:
      third_octet = base_octet + link_index * 2 + local_index_in_pair
      network = 192.168.third_octet.node_id/24

    With the default base_octet of 10:

    Node 1:
      192.168.[10, 11].1/24 -> Node 2
      192.168.[12, 13].1/24 -> Node 3

    Node 2:
      192.168.[14, 15].1/24 -> Node 3
      192.168.[10, 11].2/24 -> Node 1

    Node 3:
      192.168.[12, 13].2/24 -> Node 1
      192.168.[14, 15].2/24 -> Node 2
    """
    return f"192.168.{base_octet + link_index * 2 + local_index_in_pair}.{node_id}/24"

def ip_for_switch_link(link_index: int, node_index: int, local_index_in_pair: int,
                       base_octet: int = DEFAULT_BASE_OCTET) -> str:
    """
    /24 scheme for N-node switch topology.

    For each link_index:
      network = 192.168.(base_octet + link_index).0/24
      host = 10 + node_index * 2 + local_index_in_pair

    node_index is 0-based index in sorted cluster_machine_ids.
    local_index_in_pair is 0 for discovery iface, 1 for paired iface.

    With the default base_octet of 10, link 0 is 192.168.10.0/24.
    """
    base_octet3 = base_octet + link_index  # 192.168.<base+link_index>.X
    host = 10 + node_index * 2 + local_index_in_pair
    return f"192.168.{base_octet3}.{host}/24"

# Discovery is deliberately separate from configuration and application.

# Shell Game safety wrapper. Vendor discovery primitives above are retained.
import ipaddress
from pathlib import Path
import shlex
import subprocess
import sys

SSH_OPTIONS = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
               '-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no',
               '-o', 'ControlMaster=no', '-o', 'ControlPath=none']


def ssh_read(target, command):
    result = subprocess.run(['ssh', *SSH_OPTIONS, target, command],
                            text=True, capture_output=True, timeout=45)
    if result.returncode:
        raise ValueError(f'{target}: SSH/probe failed: {result.stderr.strip()}. '
                         'Authorize your existing public key and verify host trust interactively first.')
    return result.stdout


PROBE = r'''
import json, subprocess
from pathlib import Path
interfaces = %r
def run(*args):
    return json.loads(subprocess.check_output(args, text=True))
def value(iface, field):
    try: return (Path('/sys/class/net') / iface / field).read_text().strip()
    except OSError: return None
print(json.dumps({'identity': Path('/etc/machine-id').read_text().strip(),
    'addresses': run('ip', '-j', 'address', 'show'),
    'routes': run('ip', '-j', '-4', 'route', 'show', 'table', 'all'),
    'links': {i: {'carrier': int(value(i, 'carrier') or 0),
                  'speed': int(value(i, 'speed') or 0), 'mac': value(i, 'address')}
              for i in interfaces if value(i, 'address')}}))
''' % ALL_INTERFACES


def address_records(node):
    for interface in node['addresses']:
        for address in interface.get('addr_info', []):
            if address['family'] in ('inet', 'inet6'):
                yield interface['ifname'], ipaddress.ip_interface(
                    f"{address['local']}/{address['prefixlen']}")


def check_nonoverlap(networks, nodes, resolved=()):
    """Use actual interface prefixes and non-default routes, not textual octets."""
    management = [ipaddress.ip_network(f'{ip}/{32 if ":" not in ip else 128}') for ip in resolved]
    for node in nodes:
        management.extend(address.network for iface, address in address_records(node)
                          if iface not in ALL_INTERFACES)
        for route in node.get('routes', []):
            dst = route.get('dst', 'default')
            if dst != 'default' and route.get('dev') not in ALL_INTERFACES:
                management.append(ipaddress.ip_network(dst, strict=False))
    for network in map(ipaddress.ip_network, networks):
        for other in management:
            if network.version == other.version and network.overlaps(other):
                raise ValueError(f'Fabric {network} overlaps management/nonfabric network {other}; choose another --base-octet')


def probe_link(target, iface, source, peer):
    command = shlex.join(['ip', '-j', 'route', 'get', peer, 'from', source, 'oif', iface])
    routes = json.loads(ssh_read(target, command))
    if len(routes) != 1 or routes[0].get('dev') != iface or routes[0].get('gateway'):
        raise ValueError(f'{target}: route to {peer} is not directly on {iface}')
    ssh_read(target, shlex.join(['ping', '-n', '-c', '2', '-W', '2', '-I', iface, peer]))


def verify_existing(nodes, probe, resolved=()):
    """Verify each expected peer link in both directions; never ping self.

    Two nodes with extra, unmatched links are explicitly a subset. We verify
    only their shared links, not the health of the absent third node/ring.
    """
    identities = [n.get('identity') for n in nodes]
    if len(nodes) not in (2, 3, 4) or not all(identities) or len(set(identities)) != len(nodes):
        raise ValueError('Roster must contain two to four distinct machine identities')
    networks = defaultdict(list)
    counts = []
    seen = set()
    for index, node in enumerate(nodes):
        count = 0
        used_ifaces = set()
        for iface, address in address_records(node):
            if iface not in ALL_INTERFACES or address.version != 4:
                continue
            link = node['links'].get(iface, {})
            if link.get('carrier') != 1 or link.get('speed', 0) < 200000:
                raise ValueError(f'{identities[index]}: {iface} is not a live 200GbE link')
            if address.ip in seen or iface in used_ifaces or address.network.prefixlen != 24:
                raise ValueError('Duplicate fabric address/interface or unexpected prefix (expected /24)')
            seen.add(address.ip)
            used_ifaces.add(iface)
            count += 1
            networks[address.network].append((index, iface, str(address.ip)))
        counts.append(count)
    if any(count not in (2, 4) for count in counts):
        raise ValueError('Missing/incomplete CX7 fabric (expected two or four configured interfaces per node)')
    check_nonoverlap([str(n) for n in networks], nodes, resolved)
    pairs = defaultdict(int)
    shared = []
    unmatched = []
    for network, endpoints in networks.items():
        members = {entry[0] for entry in endpoints}
        if len(members) == 1:
            unmatched.append(network)
            continue
        if len(members) != 2 or len(endpoints) not in (2, 4):
            raise ValueError(f'Unsupported topology on {network}')
        per_node = [sum(e[0] == member for e in endpoints) for member in members]
        if len(set(per_node)) != 1:
            raise ValueError(f'Asymmetric topology on {network}')
        pairs[tuple(sorted(members))] += 1
        shared.append(endpoints)
    if len(nodes) == 4:
        adj = defaultdict(set)
        for (a, b), c in pairs.items():
            if c == 2:
                adj[a].add(b)
                adj[b].add(a)
        visited = set()
        cur = 0
        while cur not in visited and len(adj[cur]) == 2:
            visited.add(cur)
            nxt = adj[cur] - visited
            cur = next(iter(nxt)) if nxt else (0 if len(visited) == 4 and 0 in adj[cur] else cur)
        if counts != [4, 4, 4, 4] or unmatched or len(pairs) != 4 or len(visited) != 4 or cur != 0 or any(len(e) != 2 for e in shared):
            raise ValueError('Expected complete four-node ring: two shared subnets per adjacent pair, four interfaces per node')
        topology = 'ring4'
    elif len(nodes) == 3:
        if counts == [4, 4, 4] and not unmatched and dict(pairs) == {(0, 1): 2, (0, 2): 2, (1, 2): 2} and all(len(e) == 2 for e in shared):
            topology = 'ring3'
        elif counts == [4, 4, 4] and len(shared) == 4 and len(unmatched) == 4 and all(len(e) == 2 for e in shared):
            topology = 'existing-subset'
        else:
            raise ValueError('Expected complete three-node ring: two shared subnets per pair, four interfaces per node')
    else:
        if not shared:
            raise ValueError('No shared fabric peer links between the requested nodes')
        if unmatched:
            if counts != [4, 4] or len(shared) != 2 or any(len(e) != 2 for e in shared) or len(unmatched) != 4:
                raise ValueError('Incomplete two-node subset; refusing to treat it as a direct topology')
            topology = 'existing-subset'
        else:
            if counts[0] != counts[1] or any(len(e) != 4 for e in shared):
                raise ValueError('Expected vendor two-node direct topology: two addresses per node per cable')
            topology = 'direct2'
    for endpoints in shared:
        for index, iface, source in endpoints:
            for peer_index, _, peer in endpoints:
                if index != peer_index:
                    probe(nodes[index].get('target', identities[index]), iface, source, peer)
    return topology


def read_nodes(targets, user):
    import re
    normalized = []
    resolved = set()
    for target in targets:
        if not re.fullmatch(r'(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*', target):
            raise ValueError(f'Unsafe/unsupported SSH target: {target}')
        target = target if '@' in target else f'{user}@{target}'
        # ssh -G resolves Host aliases without connecting or changing trust.
        config = subprocess.run(['ssh', '-G', *SSH_OPTIONS, target], check=True,
                                capture_output=True, text=True, timeout=10).stdout
        host = next((line.split(' ', 1)[1] for line in config.splitlines() if line.startswith('hostname ')), target.split('@')[-1])
        ips = {entry[4][0] for entry in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
        if resolved & ips:
            raise ValueError('Duplicate roster: SSH targets resolve to the same address')
        resolved.update(ips)
        normalized.append(target)
    nodes = []
    for target in normalized:
        node = json.loads(ssh_read(target, 'python3 -c ' + shlex.quote(PROBE)))
        node['target'] = target
        nodes.append(node)
    ids = [node.get('identity') for node in nodes]
    if not all(ids) or len(set(ids)) != len(ids):
        raise ValueError('Duplicate or missing machine identity in roster')
    return nodes, resolved


def plan_fabric(reports, topology, base, resolved=()):
    """Generate addresses only from a complete, reciprocal, explicit roster.

    Discovery is evidence, not authentication: machine/NIC identities must also
    match the SSH snapshots of every roster member before staging.
    """
    expected = {'direct2': 2, 'ring3': 3}.get(topology)
    if expected is None or len(reports) != expected:
        raise ValueError('Topology/roster mismatch: direct2 requires 2 nodes; ring3 requires all 3')
    span = 2 if topology == 'direct2' else 6
    if not isinstance(base, int) or not 0 <= base <= 256 - span:
        raise ValueError(f'Invalid base octet; use 0..{256 - span}')
    ids = [r['machine_id'] for r in reports]
    if len(set(ids)) != expected or len({r['identity'] for r in reports}) != expected:
        raise ValueError('Duplicate discovery or machine identity')
    by_id = dict(zip(ids, reports))
    edges = set()
    for report in reports:
        neighbors = report['neighbors']
        active = {iface for iface in DISCOVERY_INTERFACES if report['links'].get(iface, {}).get('carrier') == 1}
        if set(neighbors) != active:
            raise ValueError('Every active discovery port must have a known reciprocal peer; include the entire physical roster')
        if not neighbors or (topology == 'ring3' and set(neighbors) != set(DISCOVERY_INTERFACES)):
            raise ValueError('Incomplete discovery; run discovery on all physical nodes concurrently')
        peers = set()
        for iface, entries in neighbors.items():
            if iface not in DISCOVERY_INTERFACES or len(entries) != 1:
                raise ValueError('Only single-peer point-to-point links are supported (not switches)')
            peer_id, peer_mac = entries[0]
            if peer_id not in by_id or peer_id == report['machine_id']:
                raise ValueError('Unknown/self peer: roster does not describe the entire physical fabric')
            peers.add(peer_id)
            peer = by_id[peer_id]
            peer_ifaces = [f for f in DISCOVERY_INTERFACES if peer['links'].get(f, {}).get('mac') == peer_mac]
            if len(peer_ifaces) != 1:
                raise ValueError('Neighbor MAC not in peer SSH inventory')
            local_mac = report['links'][iface]['mac']
            if peer['neighbors'].get(peer_ifaces[0]) != [[report['machine_id'], local_mac]]:
                raise ValueError('Nonreciprocal L2 discovery; do not generate partial topology')
            for cfg_iface in DISCOVERY_TO_CONFIG_IFACES[iface]:
                link = report['links'].get(cfg_iface, {})
                if link.get('carrier') != 1 or link.get('speed', 0) < 200000:
                    raise ValueError(f'{cfg_iface}: mapped CX7 interface not live at 200GbE')
            edges.add(tuple(sorted((local_mac, peer_mac))))
        if len(peers) != expected - 1:
            raise ValueError('Discovery does not cover every expected neighbor')
    if topology == 'direct2' and len(edges) not in (1, 2):
        raise ValueError('Direct topology requires one or two physical cables')
    if topology == 'ring3' and len(edges) != 3:
        raise ValueError('Ring requires exactly three reciprocal physical links')
    networks = [f'192.168.{base + i}.0/24' for i in range(span)]
    check_nonoverlap(networks, reports, resolved)
    sorted_ids = sorted(ids)
    pairs = [(sorted_ids[i], sorted_ids[j]) for i in range(expected) for j in range(i + 1, expected)]
    plans = []
    for report in reports:
        addresses = {}
        for iface, entries in report['neighbors'].items():
            peer_id, peer_mac = entries[0]
            node_id = 1 if report['machine_id'] < peer_id else 2
            if topology == 'direct2':
                link = sorted(edges).index(tuple(sorted((report['links'][iface]['mac'], peer_mac))))
                allocate = ip_for_2node_link
            else:
                link = pairs.index(tuple(sorted((report['machine_id'], peer_id))))
                allocate = ip_for_3node_ring_link
            for index, cfg_iface in enumerate(DISCOVERY_TO_CONFIG_IFACES[iface]):
                addresses[cfg_iface] = allocate(link, node_id, index, base)
        plans.append({'identity': report['identity'], 'addresses': addresses,
                      'links': report['links'], 'topology': topology})
    return plans


def discover_local(output):
    """Explicit local administrator step: raw L2 frames, no network config writes."""
    if os.geteuid() != 0:
        raise ValueError('L2 discovery needs raw sockets. Run locally: sudo python3 THIS_FILE --discover REPORT.json (interactive sudo is supported)')
    if Path(output).exists():
        raise ValueError('Discovery output already exists; choose a new file')
    snapshot = json.loads(subprocess.check_output([sys.executable, '-c', PROBE], text=True))
    machine_id = get_local_machine_id()
    active = [iface for iface in DISCOVERY_INTERFACES if iface_link_up(iface)]
    if not active:
        raise ValueError('No active CX7 discovery ports; check cables or explicitly choose --lan-only')
    neighbors = defaultdict(set)
    stop = threading.Event()
    threads = []
    # Preflight sockets so privilege/interface errors cannot be swallowed by threads.
    for iface in active:
        create_socket(iface).close()
    try:
        for iface in active:
            for function, args in ((listener_thread, (iface, stop, get_mac(iface), machine_id, neighbors)),
                                   (sender_thread, (iface, stop, machine_id))):
                thread = threading.Thread(target=function, args=args, daemon=True)
                thread.start()
                threads.append(thread)
        time.sleep(LISTEN_SECONDS)
    finally:
        stop.set()
        for thread in threads:
            thread.join(2)
    if any(thread.is_alive() for thread in threads) or any(len(neighbors[i]) != 1 for i in active):
        raise ValueError('Discovery incomplete or ambiguous; run all nodes concurrently and retry')
    snapshot.update(machine_id=machine_id, neighbors={i: sorted(map(list, neighbors[i])) for i in active}, collected_at=time.time())
    with open(output, 'x') as stream:
        json.dump(snapshot, stream, indent=2)
    print(f'Discovery report staged at {output}; no network configuration changed')


def stage_cluster(nodes, resolved, reports_dir, output, topology, base):
    reports = [json.loads(path.read_text()) for path in Path(reports_dir).glob('*.json')]
    if len(reports) != len(nodes):
        raise ValueError('Reports directory must contain exactly one fresh discovery JSON per roster node')
    by_identity = {r['identity']: r for r in reports}
    for node in nodes:
        report = by_identity.get(node['identity'])
        if report is None or report['links'] != node['links'] or not 0 <= time.time() - report.get('collected_at', 0) < 900:
            raise ValueError('Discovery report missing, stale (>15 minutes), or differs from live SSH NIC inventory')
        # Refuse to repair/readdress existing fabric, including a two-node slice of a ring.
        if any(iface in ALL_INTERFACES and address.version == 4 for iface, address in address_records(node)):
            raise ValueError('Existing fabric addresses found: repair through the owning fabric tool; this helper only stages unconfigured fabrics')
        report['addresses'], report['routes'] = node['addresses'], node['routes']
    reports = [by_identity[n['identity']] for n in nodes]
    plans = plan_fabric(reports, topology, base, resolved)
    directory = Path(output)
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    for plan in plans:
        plan.update(created_at=time.time(), management_addresses=sorted(resolved))
        path = directory / (plan['identity'] + '.json')
        path.write_text(json.dumps(plan, indent=2) + '\n')
        path.with_suffix('.yaml').write_text(build_netplan_yaml(plan['addresses']))
    print(f'Staged {len(plans)} plans in {directory}; NOTHING applied. Review JSON/YAML and use the explicit local administrator step (--help).')


MANAGED_FILE = '60-shell-game-cx7.yaml'
STATE_DIR = Path('var/lib/shell-game/fabric')


def validate_netplan_scope(config, interfaces, links):
    """Fail closed on existing ownership; never delete a NetworkManager profile.

    Ambiguous matches/bonds/bridges require the existing network administrator,
    not a YAML filename heuristic. Even a CX7-only override is left untouched.
    """
    import fnmatch
    network = config.get('network', {})
    for kind, definitions in network.items():
        if kind in ('version', 'renderer'):
            continue
        if not isinstance(definitions, dict):
            raise ValueError(f'Cannot safely inspect netplan {kind}')
        for name, properties in definitions.items():
            if not isinstance(properties, dict):
                raise ValueError('Unrecognized netplan structure; manual review required')
            match = properties.get('match', {})
            touches = name in interfaces or properties.get('set-name') in interfaces
            touches |= bool(set(properties.get('interfaces', [])) & set(interfaces))
            if match:
                # Driver-only or unknown match rules may own all CX7 devices.
                if set(match) - {'name', 'macaddress'}:
                    touches = True
                if 'name' in match:
                    touches |= any(fnmatch.fnmatchcase(iface, match['name']) for iface in interfaces)
                if 'macaddress' in match:
                    touches |= any(links.get(iface, {}).get('mac', '').lower() == match['macaddress'].lower() for iface in interfaces)
            if touches:
                raise ValueError(f'Existing netplan {kind}.{name} may own selected CX7 ports. No file/profile was deleted. Have the network administrator resolve ownership with a separate backed-up transaction.')


def transaction_directory(txid, root):
    import re
    if not re.fullmatch('[a-f0-9]{32}', txid):
        raise ValueError('Invalid transaction ID')
    return Path(root) / STATE_DIR / txid


def rollback_transaction(txid, root=Path('/'), runner=subprocess.run):
    import hashlib
    directory = transaction_directory(txid, root)
    import fcntl
    with open(directory / 'lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (directory / 'confirmed').exists():
            return
        metadata = json.loads((directory / 'transaction.json').read_text())
        target = Path(root) / 'etc/netplan' / MANAGED_FILE
        if target.exists() or target.is_symlink():
            ownership = directory / 'inode.json'
            if not ownership.exists():
                raise ValueError('Transaction did not publish this file; refusing to remove concurrent configuration')
            device, inode = json.loads(ownership.read_text())
            stat = target.lstat()
            if target.is_symlink() or (stat.st_dev, stat.st_ino) != (device, inode) or hashlib.sha256(target.read_bytes()).hexdigest() != metadata['sha256']:
                raise ValueError('Managed file changed outside transaction; refusing to delete it. Restore from backup at ' + str(directory))
            target.unlink()
        # Only our newly-created file was changed; existing netplan/NM files
        # remain byte-for-byte intact, and full backups are available for recovery.
        runner(['netplan', 'apply'], check=True, timeout=90)
        (directory / 'rolled-back').touch(mode=0o600)


def apply_transaction(plan, root=Path('/'), runner=subprocess.run):
    """Called only by explicit local admin command; tests inject a scratch root.

    Backup and arm a systemd timer before creating the one new netplan file.
    The timer runs a root-owned copy of this script, independent of SSH/repo.
    """
    import hashlib
    import shutil
    import uuid
    root = Path(root)
    target = root / 'etc/netplan' / MANAGED_FILE
    if target.exists() or target.is_symlink():
        raise ValueError(f'{target} already exists; refusing to replace existing ownership')
    txid = uuid.uuid4().hex
    directory = transaction_directory(txid, root)
    directory.mkdir(parents=True, mode=0o700)
    shutil.copytree(root / 'etc/netplan', directory / 'netplan', symlinks=True)
    nm = root / 'etc/NetworkManager/system-connections'
    if nm.exists():
        shutil.copytree(nm, directory / 'NetworkManager-system-connections', symlinks=True)
    yaml = build_netplan_yaml(plan['addresses'])
    metadata = {'sha256': hashlib.sha256(yaml.encode()).hexdigest(), 'plan': plan}
    (directory / 'transaction.json').write_text(json.dumps(metadata))
    helper = directory / 'rollback.py'
    shutil.copyfile(__file__, helper)
    helper.chmod(0o600)
    (directory / 'lock').touch(mode=0o600)
    unit = 'shell-game-fabric-' + txid
    runner(['systemd-run', '--unit=' + unit, '--on-active=300s', '--timer-property=AccuracySec=1s',
            '/usr/bin/python3', str(helper), '--rollback', txid], check=True, timeout=20)
    # Must actually have an active timer, not merely a successful launch request.
    runner(['systemctl', 'is-active', '--quiet', unit + '.timer'], check=True, timeout=10)
    pending = target.with_name('.' + txid + '.pending')
    try:
        descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(yaml)
            stream.flush()
            os.fsync(stream.fileno())
        # Record ownership before atomic publication so timer/crash recovery can
        # distinguish our inode from a concurrent administrator's identical file.
        stat = pending.stat()
        with open(directory / 'inode.json', 'x') as stream:
            json.dump([stat.st_dev, stat.st_ino], stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic no-clobber publication: netplan never sees a partially written YAML.
        os.link(pending, target)
        pending.unlink()
        runner(['netplan', 'generate'], check=True, timeout=60)
        runner(['netplan', 'apply'], check=True, timeout=90)
    except BaseException:
        pending.unlink(missing_ok=True)
        rollback_transaction(txid, root=root, runner=runner)
        raise
    print(f'Applied locally, NOT yet verified. Transaction {txid}; rollback in 300 seconds. '
          f'Backup: {directory}. Reconnect over management SSH and run the full roster --check, '
          'then explicitly confirm locally before the deadline. No confirmation means rollback.')
    return txid


def validate_nm_profile(profile, interfaces, links):
    if profile.get('connection.type') != '802-3-ethernet':
        return
    iface = profile.get('connection.interface-name', '')
    mac = profile.get('802-3-ethernet.mac-address', '').lower()
    if iface in interfaces or (mac and mac in {links.get(i, {}).get('mac', '').lower() for i in interfaces}):
        raise ValueError('Existing NM Ethernet profile owns a selected CX7 port; refusing automatic cleanup')
    if not iface and not mac and profile.get('connection.autoconnect') != 'no':
        raise ValueError('Unbound autoconnect NM Ethernet profile could claim CX7 ports; administrator review required')


def local_apply(path):
    if os.geteuid() != 0:
        raise ValueError('Run this local step with interactive sudo; passwordless sudo is NOT required')
    if not sys.stdin.isatty():
        raise ValueError('Local apply requires an interactive administrator terminal')
    plan = json.loads(Path(path).read_text())
    current = json.loads(subprocess.check_output([sys.executable, '-c', PROBE], text=True))
    if current['identity'] != plan['identity'] or current['links'] != plan['links']:
        raise ValueError('Plan is for a different machine or NIC/link inventory changed')
    if not 0 <= time.time() - plan.get('created_at', 0) < 900:
        raise ValueError('Staged plan expired (15 minutes); rediscover/re-stage')
    if any(iface in ALL_INTERFACES and address.version == 4 for iface, address in address_records(current)):
        raise ValueError('Existing fabric addresses found; refusing to rewrite an existing ring/direct fabric')
    addresses = plan['addresses']
    if not addresses or not set(addresses) <= set(ALL_INTERFACES):
        raise ValueError('Plan must only configure CX7 interfaces')
    networks = []
    for value in addresses.values():
        address = ipaddress.ip_interface(value)
        if address.version != 4 or address.network.prefixlen != 24:
            raise ValueError('Plan requires IPv4 /24 addresses')
        networks.append(str(address.network))
    check_nonoverlap(networks, [current], plan['management_addresses'])
    # netplan supplies its YAML parser on DGX OS. No PyYAML dependency is needed
    # for orchestration/check/discovery; only the explicit admin preflight uses it.
    config_yaml = subprocess.check_output(['netplan', 'get'], text=True, timeout=20)
    parsed = subprocess.check_output(['/usr/bin/python3', '-c',
        'import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.stdin) or {}))'],
        input=config_yaml, text=True, timeout=20)
    validate_netplan_scope(json.loads(parsed), addresses, current['links'])
    # Netplan does not expose manually-created active NM profiles. Refuse them too.
    nm = subprocess.run(['nmcli', '-t', '-f', 'DEVICE,CONNECTION', 'device', 'status'],
                        check=True, text=True, capture_output=True, timeout=20)
    for line in nm.stdout.splitlines():
        device, _, connection = line.partition(':')
        if device in addresses and connection not in ('', '--'):
            raise ValueError(f'{device} has active NM profile {connection}; administrator must resolve it without deleting management profiles')
    uuids = subprocess.check_output(['nmcli', '-g', 'UUID', 'connection', 'show'], text=True, timeout=20).splitlines()
    for uuid in uuids:
        # Read inactive profiles as well: they can autoconnect during netplan apply.
        profile = {}
        for field in ('connection.type', 'connection.interface-name', 'connection.autoconnect'):
            profile[field] = subprocess.check_output(['nmcli', '-g', field, 'connection', 'show', 'uuid', uuid], text=True, timeout=20).strip()
        if profile['connection.type'] == '802-3-ethernet':
            profile['802-3-ethernet.mac-address'] = subprocess.check_output(
                ['nmcli', '-g', '802-3-ethernet.mac-address', 'connection', 'show', 'uuid', uuid], text=True, timeout=20).strip().replace('\\:', ':')
        validate_nm_profile(profile, addresses, current['links'])
    print(build_netplan_yaml(addresses))
    if input('Type APPLY to arm rollback and install only this new CX7 file: ') != 'APPLY':
        raise ValueError('Apply cancelled; no changes')
    apply_transaction(plan)


def confirm_transaction(txid):
    if os.geteuid() != 0 or not sys.stdin.isatty():
        raise ValueError('Confirm locally with interactive sudo after fresh full-roster --check')
    directory = transaction_directory(txid, Path('/'))
    import fcntl
    with open(directory / 'lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (directory / 'rolled-back').exists():
            raise ValueError('Transaction already rolled back; cannot confirm')
        plan = json.loads((directory / 'transaction.json').read_text())['plan']
        current = json.loads(subprocess.check_output([sys.executable, '-c', PROBE], text=True))
        actual = {iface: str(address) for iface, address in address_records(current) if iface in ALL_INTERFACES and address.version == 4}
        if actual != plan['addresses']:
            raise ValueError('Actual fabric differs from staged plan; leaving rollback armed')
        if input('After reconnecting over management and passing full-roster --check, type VERIFIED: ') != 'VERIFIED':
            raise ValueError('Not confirmed; timed rollback remains armed')
        (directory / 'confirmed').touch(mode=0o600)
        subprocess.run(['systemctl', 'stop', 'shell-game-fabric-' + txid + '.timer'], check=True, timeout=20)
        print('Administrator confirmed; timed rollback disarmed. No NCCL performance claim.')


WORKFLOW = '''
Default/--check: read-only SSH inventory, management-subnet overlap, per-link
route and interface-bound ping verification. No sudo and no known_hosts writes.
Existing ring/direct fabric is never reconfigured; a two-node application subset
verifies only its shared links, preserving the physical three-node ring.

Unconfigured fabric (explicit administrator steps; no automatic remote writes):
  1. On EVERY physical node concurrently, within the 20-second discovery window:
     sudo python3 detect_and_configure_cluster_networking.py --discover node.json
     Copy only those JSON reports into a local directory (no private keys).
  2. setup-cluster.sh --stage NEW_DIR --reports REPORTS --topology direct2 A B
     or --topology ring3 A B C. Reports/plans expire after 15 minutes.
  3. Review/copy each plan to its matching node. In a local administrator terminal:
     sudo python3 detect_and_configure_cluster_networking.py --local-apply PLAN.json
     This refuses existing CX7 ownership rather than deleting any NM/netplan file.
     Full backups + a verified 300-second systemd rollback timer precede changes.
  4. Apply on all nodes within the rollback window. Reconnect via management SSH,
     run setup-cluster.sh --check on the FULL physical roster, then on each node:
     sudo python3 detect_and_configure_cluster_networking.py --confirm TRANSACTION
     Failure/no confirmation removes only our new file and reapplies old config.
Interactive sudo is supported; blanket passwordless sudo is never required.
No --force / --apply-netplan-yaml bypass. Missing fabric is an error unless
--lan-only is explicitly selected. This is NOT an NCCL performance benchmark.
'''


def cluster_main(argv):
    parser = argparse.ArgumentParser(description='Safe Spark fabric verification and staging.',
                                     epilog=WORKFLOW, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--stage', metavar='NEW_DIR', help='Stage reviewed plans locally, never apply')
    mode.add_argument('--lan-only', action='store_true', help='Explicitly accept management LAN only; no fabric performance claim')
    parser.add_argument('--reports', help='Directory of fresh local-admin discovery JSON reports')
    parser.add_argument('--topology', choices=('direct2', 'ring3'), help='Physical topology, NOT application node count')
    parser.add_argument('--base-octet', type=int, default=os.environ.get('REEF_FABRIC_BASE_OCTET', '10'))
    parser.add_argument('--user', default=os.environ.get('REEF_WORKER_USER', os.environ.get('WORKER_USER', os.environ.get('USER', 'nvidia'))))
    parser.add_argument('nodes', nargs='+')
    args = parser.parse_args(argv)
    if not 2 <= len(args.nodes) <= 4:
        parser.error('provide two to four distinct nodes')
    if args.stage and (not args.reports or not args.topology):
        parser.error('--stage requires --reports and an explicit physical --topology')
    if not args.stage and (args.reports or args.topology):
        parser.error('--reports/--topology are only valid with --stage')
    nodes, resolved = read_nodes(args.nodes, args.user)
    if args.lan_only:
        print('LAN-only explicitly selected; SSH verified; fabric NOT verified or changed')
        return 0
    try:
        topology = verify_existing(nodes, probe_link, resolved)
    except ValueError as exc:
        if args.stage:
            stage_cluster(nodes, resolved, args.reports, args.stage, args.topology, args.base_octet)
            return 0
        raise ValueError(f'{exc}. No changes. See --help for staged/local-admin setup or explicitly use --lan-only.') from exc
    print(f'Existing fabric verified ({topology}); no changes. Link reachability is not an NCCL bandwidth benchmark.')
    if topology == 'existing-subset':
        print('Only the requested nodes/shared links were verified; the remaining ring is preserved, not reconfigured or certified.')
    return 0


def admin_main(argv):
    parser = argparse.ArgumentParser(description='Explicit node-local administrator tools; no automatic apply.',
                                     epilog=WORKFLOW, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--discover', metavar='NEW_REPORT_JSON')
    group.add_argument('--local-apply', metavar='REVIEWED_PLAN_JSON')
    group.add_argument('--confirm', metavar='TRANSACTION')
    group.add_argument('--rollback', metavar='TRANSACTION')
    args = parser.parse_args(argv)
    if args.discover:
        discover_local(args.discover)
    elif args.local_apply:
        local_apply(args.local_apply)
    elif args.confirm:
        confirm_transaction(args.confirm)
    else:
        if os.geteuid() != 0:
            raise ValueError('Rollback requires local root privileges')
        rollback_transaction(args.rollback)
    return 0


if __name__ == '__main__':
    try:
        if sys.argv[1:2] == ['--cluster']:
            sys.exit(cluster_main(sys.argv[2:]))
        sys.exit(admin_main(sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
