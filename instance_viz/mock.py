# SPDX-License-Identifier: GPL-3.0-or-later
# This file is part of OpenStack Visualiser (osviz).
#
# osviz is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.
#
# osviz is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without
# even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details. You should have received a copy of it in the
# LICENSE file; if not, see <https://www.gnu.org/licenses/>.

"""Static demo data with the same shape as :class:`InstanceBackend` output.

Enabled with ``OSVIZ_MOCK=1``. ``web-01`` is a unique name with the full
picture (two networks, an HA router, DHCP agents, two volumes); ``app`` is
shared by instances in two projects, so it shows the selection list.
``bm-db-01`` runs on a bare metal (Ironic) node, the bare metal tool's
``bm-node-01``. Any other name returns nothing.
"""

import copy
import time

from baremetal_viz.mock import BM_INSTANCE, BM_IP, BM_MAC, BM_VIF, INVENTORY_1, NODE_1, NODES as BM_NODES
from baremetal_viz.backend import sanitise
from osviz import mock_delay

_TS = "2026-10-01T09:30:00Z"
PROJECTS = {"9c1f0e4b6a2d4f0e8b1a3c5d7e9f1a2b": "web-team", "4d2e6f8a0b1c4d3e9f7a5b3c1d2e4f6a": "batch"}
_WEB, _BATCH = list(PROJECTS)

NET_APP = "e1f2a3b4-c5d6-4e7f-8a9b-0c1d2e3f4a5b"
NET_DB = "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d"
NET_EXT = "0f0e0d0c-0b0a-4908-8706-050403020100"
SUB_APP = "5b0c9a7e-2d1f-4e3c-9b8a-7f6e5d4c3b2a"
SUB_APP6 = "6c1d0b8f-3e2a-4f4d-8c9b-8a7f6e5d4c3b"
SUB_DB = "8d2e1c9a-4f3b-4a5e-9d0c-9b8a7f6e5d4c"
ROUTER = "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f"
SG_DEFAULT = "9a8b7c6d-0000-4000-8000-000000000001"
SG_WEB = "9a8b7c6d-0000-4000-8000-000000000002"


def _server(sid, name, project, host, status="ACTIVE", volumes=(), image=True):
    return {
        "id": sid, "name": name, "status": status, "tenant_id": project, "user_id": "u-0001",
        "OS-EXT-STS:power_state": 1 if status == "ACTIVE" else 4, "OS-EXT-STS:vm_state": status.lower(),
        "OS-EXT-STS:task_state": None, "OS-EXT-AZ:availability_zone": "nova",
        "OS-EXT-SRV-ATTR:host": host, "OS-EXT-SRV-ATTR:hypervisor_hostname": f"{host}.cloud.example.com",
        "OS-EXT-SRV-ATTR:instance_name": "instance-0000" + sid[:4],
        "OS-EXT-SRV-ATTR:root_device_name": "/dev/vda",
        "key_name": "ops-key", "created": _TS, "updated": _TS, "OS-SRV-USG:launched_at": _TS,
        "flavor": {"original_name": "m1.large", "vcpus": 4, "ram": 8192, "disk": 40, "ephemeral": 0,
                   "swap": 0, "extra_specs": {"hw:cpu_policy": "shared"}},
        "image": {"id": "1a2b3c4d-0000-4000-8000-0000000000aa"} if image else "",
        "security_groups": [{"name": "default"}, {"name": "web"}],
        "os-extended-volumes:volumes_attached": [{"id": v, "delete_on_termination": i == 0 and not image}
                                                 for i, v in enumerate(volumes)],
        "addresses": {},
        "locked": False,
    }


def _port(pid, server, network, ips, mac, host, groups=(SG_DEFAULT, SG_WEB), fips=()):
    return {
        "id": pid, "name": "", "status": "ACTIVE", "admin_state_up": True, "network_id": network,
        "mac_address": mac, "fixed_ips": [{"subnet_id": s, "ip_address": a} for s, a in ips],
        "device_owner": "compute:nova", "device_id": server, "binding:host_id": host,
        "binding:vif_type": "ovs", "binding:vnic_type": "normal", "port_security_enabled": True,
        "security_groups": list(groups), "allowed_address_pairs": [], "dns_name": "", "mtu": 1450,
        "project_id": _WEB, "floating_ips": [
            {"id": f"f1f1f1f1-0000-4000-8000-00000000000{i}", "floating_ip_address": f, "status": "ACTIVE",
             "fixed_ip_address": ips[0][1], "floating_network_id": NET_EXT, "router_id": ROUTER}
            for i, f in enumerate(fips)],
    }


def _agent(aid, kind, host, alive=True, ha_state=None, mode=None):
    return {"id": aid, "agent_type": kind, "host": host, "alive": alive, "admin_state_up": True,
            "binary": "neutron-l3-agent" if kind == "L3 agent" else "neutron-dhcp-agent",
            "ha_state": ha_state, "availability_zone": "nova", "heartbeat_timestamp": "2026-10-22 09:30:00",
            "configurations": {"agent_mode": mode} if mode else {}}


def _subnet(sid, network, name, cidr, gateway, version=4, dhcp=True):
    return {"id": sid, "network_id": network, "name": name, "cidr": cidr, "gateway_ip": gateway,
            "ip_version": version, "enable_dhcp": dhcp, "dns_nameservers": ["10.0.0.53"] if version == 4 else [],
            "allocation_pools": [{"start": cidr.rsplit(".", 1)[0] + ".10", "end": cidr.rsplit(".", 1)[0] + ".250"}]
            if version == 4 else [], "host_routes": [], "project_id": _WEB,
            "ipv6_ra_mode": "slaac" if version == 6 else None, "ipv6_address_mode": "slaac" if version == 6 else None}


def _dhcp_port(n, network, subnet, ip, host):
    return {"id": f"d0d0d0d0-0000-4000-8000-{n:012d}", "network_id": network, "status": "ACTIVE",
            "device_owner": "network:dhcp", "device_id": f"dhcp-{host}-{network}", "binding:host_id": host,
            "fixed_ips": [{"subnet_id": subnet, "ip_address": ip}]}


_RULES = {
    SG_DEFAULT: [
        {"id": "r1", "direction": "egress", "ethertype": "IPv4", "protocol": None},
        {"id": "r2", "direction": "egress", "ethertype": "IPv6", "protocol": None},
        {"id": "r3", "direction": "ingress", "ethertype": "IPv4", "protocol": None, "remote_group_id": SG_DEFAULT},
        {"id": "r4", "direction": "ingress", "ethertype": "IPv6", "protocol": None, "remote_group_id": SG_DEFAULT},
    ],
    SG_WEB: [
        {"id": "r5", "direction": "ingress", "ethertype": "IPv4", "protocol": "tcp", "port_range_min": 443,
         "port_range_max": 443, "remote_ip_prefix": "0.0.0.0/0", "description": "HTTPS"},
        {"id": "r6", "direction": "ingress", "ethertype": "IPv4", "protocol": "tcp", "port_range_min": 22,
         "port_range_max": 22, "remote_ip_prefix": "192.0.2.0/24", "description": "SSH from bastion"},
        {"id": "r7", "direction": "ingress", "ethertype": "IPv4", "protocol": "icmp",
         "remote_ip_prefix": "0.0.0.0/0"},
    ],
}

_WEB01 = "a1b2c3d4-1111-4aaa-8bbb-000000000001"
_APP_A = "a1b2c3d4-2222-4aaa-8bbb-000000000002"
_APP_B = "a1b2c3d4-3333-4aaa-8bbb-000000000003"
_VOL_ROOT = "b0b0b0b0-0000-4000-8000-000000000001"
_VOL_DATA = "b0b0b0b0-0000-4000-8000-000000000002"

SERVERS = {
    _WEB01: _server(_WEB01, "web-01", _WEB, "compute-03", volumes=(_VOL_ROOT, _VOL_DATA), image=False),
    _APP_A: _server(_APP_A, "app", _WEB, "compute-01"),
    _APP_B: _server(_APP_B, "app", _BATCH, "compute-02", status="SHUTOFF"),
    BM_INSTANCE: dict(_server(BM_INSTANCE, "bm-db-01", _WEB, "ironic-compute"),
                      **{"OS-EXT-SRV-ATTR:hypervisor_hostname": NODE_1,
                         "flavor": {"original_name": "bm.gold", "vcpus": 64, "ram": 524288, "disk": 1780,
                                    "ephemeral": 0, "swap": 0,
                                    "extra_specs": {"resources:CUSTOM_BAREMETAL_GOLD": "1", "resources:VCPU": "0"}},
                         "security_groups": [{"name": "default"}]}),
}

_NETWORKS = {
    NET_APP: {"id": NET_APP, "name": "app-net", "status": "ACTIVE", "admin_state_up": True, "mtu": 1450,
              "provider:network_type": "vxlan", "provider:segmentation_id": 1042, "router:external": False,
              "shared": False, "port_security_enabled": True, "project_id": _WEB,
              "subnets": [_subnet(SUB_APP, NET_APP, "app-v4", "10.10.0.0/24", "10.10.0.1"),
                          _subnet(SUB_APP6, NET_APP, "app-v6", "fd00:10::/64", "fd00:10::1", version=6),
                          _subnet("9e3f2d1b-5a4c-4b6f-8e1d-0c9b8a7f6e5d", NET_APP, "app-spare", "10.10.9.0/24",
                                  "10.10.9.1")],
              "dhcp_ports": [_dhcp_port(1, NET_APP, SUB_APP, "10.10.0.2", "network-01"),
                             _dhcp_port(2, NET_APP, SUB_APP, "10.10.0.3", "network-02")],
              "dhcp_agents": [_agent("ag-d1", "DHCP agent", "network-01"),
                              _agent("ag-d2", "DHCP agent", "network-02")]},
    NET_DB: {"id": NET_DB, "name": "db-net", "status": "ACTIVE", "admin_state_up": True, "mtu": 1500,
             "provider:network_type": "vlan", "provider:segmentation_id": 210,
             "provider:physical_network": "physnet1", "router:external": False, "shared": True,
             "project_id": _WEB,
             "subnets": [_subnet(SUB_DB, NET_DB, "db-v4", "172.16.20.0/24", None, dhcp=False)],
             "dhcp_ports": [], "dhcp_agents": [_agent("ag-d1", "DHCP agent", "network-01")]},
}

_ROUTER = {
    "id": ROUTER, "name": "web-router", "status": "ACTIVE", "admin_state_up": True, "ha": True,
    "distributed": False, "project_id": _WEB, "availability_zones": ["nova"],
    "external_gateway_info": {"network_id": NET_EXT, "enable_snat": True,
                              "external_fixed_ips": [{"subnet_id": "ext-sub", "ip_address": "203.0.113.2"}]},
    "routes": [{"destination": "192.0.2.0/24", "nexthop": "10.10.0.254"}],
    "interfaces": [
        {"port_id": "r0r0r0r0-0000-4000-8000-000000000001", "network_id": NET_APP, "subnet_id": SUB_APP,
         "ip_address": "10.10.0.1", "owner": "network:ha_router_replicated_interface"},
        {"port_id": "r0r0r0r0-0000-4000-8000-000000000002", "network_id": NET_APP, "subnet_id": SUB_APP6,
         "ip_address": "fd00:10::1", "owner": "network:ha_router_replicated_interface"},
    ],
    "l3_agents": [_agent("ag-l1", "L3 agent", "network-01", ha_state="active"),
                  _agent("ag-l2", "L3 agent", "network-02", ha_state="standby"),
                  _agent("ag-l3", "L3 agent", "network-03", alive=False, ha_state="standby")],
    "gateway_ports": [],
}

_HYPERVISOR = {
    "hypervisor_type": "QEMU", "hypervisor_version": 8002000, "state": "up", "status": "enabled",
    "vcpus": 64, "vcpus_used": 38, "memory_mb": 515072, "memory_mb_used": 301056, "local_gb": 1800,
    "local_gb_used": 640, "running_vms": 17,
}


def _volume(vid, name, server, device, size, vtype, bootable=False):
    return {"id": vid, "name": name, "status": "in-use", "size": size, "volume_type": vtype,
            "bootable": "true" if bootable else "false", "encrypted": vtype == "encrypted",
            "multiattach": False, "availability_zone": "nova", "os-vol-host-attr:host": "cinder-01@ceph#ceph",
            "created_at": _TS, "description": None,
            "attachments": [{"server_id": server, "device": device, "host_name": "compute-03",
                             "attachment_id": "att-" + vid[-4:]}]}


def topology(server_id):
    server = copy.deepcopy(SERVERS[server_id])
    host = server["OS-EXT-SRV-ATTR:host"]
    if server_id == _WEB01:
        ports = [_port("c0c0c0c0-0000-4000-8000-000000000001", server_id, NET_APP,
                       [(SUB_APP, "10.10.0.21"), (SUB_APP6, "fd00:10::21")], "fa:16:3e:00:01:21", host,
                       fips=["203.0.113.40"]),
                 _port("c0c0c0c0-0000-4000-8000-000000000002", server_id, NET_DB,
                       [(SUB_DB, "172.16.20.21")], "fa:16:3e:00:02:21", host, groups=(SG_DEFAULT,))]
        networks = [copy.deepcopy(_NETWORKS[NET_APP]), copy.deepcopy(_NETWORKS[NET_DB])]
        routers = [copy.deepcopy(_ROUTER)]
        volumes = [_volume(_VOL_ROOT, "web-01-root", server_id, "/dev/vda", 40, "ssd", bootable=True),
                   _volume(_VOL_DATA, "web-01-data", server_id, "/dev/vdb", 500, "encrypted")]
        aggregates = ["ssd-hosts"]
    elif server_id == BM_INSTANCE:
        port = _port(BM_VIF, server_id, NET_DB, [(SUB_DB, BM_IP)], BM_MAC, NODE_1, groups=(SG_DEFAULT,))
        port.update({"device_owner": "baremetal:none", "binding:vif_type": "other", "binding:vnic_type": "baremetal"})
        ports = [port]
        networks = [copy.deepcopy(_NETWORKS[NET_DB])]
        routers, volumes, aggregates = [], [], ["baremetal"]
    else:
        n = int(server_id[-1])
        ports = [_port(f"c0c0c0c0-0000-4000-8000-00000000001{n}", server_id, NET_APP,
                       [(SUB_APP, f"10.10.0.{30 + n}")], f"fa:16:3e:00:01:{30 + n:02x}", host, groups=(SG_DEFAULT,))]
        networks = [copy.deepcopy(_NETWORKS[NET_APP])]
        routers = [copy.deepcopy(_ROUTER)]
        volumes = []
        aggregates = []
    for p in ports:
        net = next(nw for nw in networks if nw["id"] == p["network_id"])
        server["addresses"].setdefault(net["name"], []).extend(
            [{"addr": ip["ip_address"], "OS-EXT-IPS:type": "fixed", "OS-EXT-IPS-MAC:mac_addr": p["mac_address"]}
             for ip in p["fixed_ips"]]
            + [{"addr": f["floating_ip_address"], "OS-EXT-IPS:type": "floating",
                "OS-EXT-IPS-MAC:mac_addr": p["mac_address"]} for f in p["floating_ips"]])
    used = {g for p in ports for g in p["security_groups"]}
    groups = [{"id": g, "name": "default" if g == SG_DEFAULT else "web", "description": "", "stateful": True,
               "project_id": server["tenant_id"], "security_group_rules": copy.deepcopy(_RULES[g])}
              for g in (SG_DEFAULT, SG_WEB) if g in used]
    return {
        "server": server,
        "project": {"id": server["tenant_id"], "name": PROJECTS[server["tenant_id"]]},
        "image": None if not server["image"] else {"id": server["image"]["id"], "name": "ubuntu-24.04"},
        "hypervisor": dict(_HYPERVISOR, id=f"hv-{host}", hypervisor_hostname=server["OS-EXT-SRV-ATTR:hypervisor_hostname"],
                           host_ip=f"192.168.10.{host[-1]}", service={"host": host, "disabled_reason": None},
                           **({"hypervisor_type": "ironic", "hypervisor_version": 1} if server_id == BM_INSTANCE else {})),
        "baremetal": {"node": sanitise(copy.deepcopy(BM_NODES[NODE_1])), "inventory": copy.deepcopy(INVENTORY_1)}
        if server_id == BM_INSTANCE else None,
        "aggregates": aggregates,
        "ports": ports,
        "networks": networks,
        "routers": routers,
        "security_groups": groups,
        "volumes": volumes,
        "networks_by_id": {NET_APP: "app-net", NET_DB: "db-net", NET_EXT: "public"},
        "security_group_names": {SG_DEFAULT: "default", SG_WEB: "web"},
        "warnings": [],
    }


class MockBackend:
    def reset(self):
        pass

    def search(self, query):
        time.sleep(mock_delay())
        found = sorted((s for s in SERVERS.values() if query == s["id"] or query.lower() == s["name"].lower()),
                       key=lambda s: s["name"] != query)
        return [{"id": s["id"], "name": s["name"], "status": s["status"], "project_id": s["tenant_id"],
                 "project_name": PROJECTS[s["tenant_id"]], "created": s["created"],
                 "hypervisor": s["OS-EXT-SRV-ATTR:hypervisor_hostname"],
                 "baremetal_node": NODE_1 if s["id"] == BM_INSTANCE else None,
                 "addresses": sorted(a["addr"] for net in topology(s["id"])["server"]["addresses"].values()
                                     for a in net)}
                for s in found]

    def topology(self, server_id):
        time.sleep(mock_delay())
        return topology(server_id)
