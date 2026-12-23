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

"""Static demo data with the same shape as :class:`BaremetalBackend` output.

Enabled with ``OSVIZ_MOCK=1``:

* ``bm-node-01``: an IPMI-managed server, deployed, running the instance
  ``bm-db-01`` (:data:`BM_INSTANCE`, also in the instance search demo), with a
  full inspection inventory, LLDP switch ports and a bond
* ``bm-node-02``: a Redfish-managed server, available, inventory from
  ironic-inspector
* ``bm-node-03``: in maintenance after a failed clean, never inspected
* searches: ``bm-node-01``, a node UUID, ``b1b1b1b1-0000-4000-8000-000000000001``
  (the instance), ``3c:fd:fe:a0:00:11`` (a port's MAC) or ``10.99.0.11`` (a BMC)
"""

import copy
import time

from osviz import mock_delay

from .backend import InvalidQuery, classify, sanitise
from .viewmodel import bmc

NODE_1 = "a1a1a1a1-0000-4000-8000-000000000001"
NODE_2 = "a1a1a1a1-0000-4000-8000-000000000002"
NODE_3 = "a1a1a1a1-0000-4000-8000-000000000003"
BM_INSTANCE = "b1b1b1b1-0000-4000-8000-000000000001"
_PROJECT = "9c1f0e4b6a2d4f0e8b1a3c5d7e9f1a2b"  # instance_viz.mock's web-team
# The instance's Neutron port: on instance_viz.mock's db-net (NET_DB, SUB_DB).
BM_VIF = "f3f3f3f3-0000-4000-8000-000000000001"
BM_MAC = "3c:fd:fe:a0:00:11"
BM_IP = "172.16.20.40"
_NET_DB = "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d"
_SUB_DB = "8d2e1c9a-4f3b-4a5e-9d0c-9b8a7f6e5d4c"


def _node(uuid, name, **fields):
    base = {
        "uuid": uuid, "name": name, "description": None, "driver": "ipmi", "resource_class": "baremetal.gold",
        "power_state": "power off", "target_power_state": None, "provision_state": "available",
        "target_provision_state": None, "maintenance": False, "maintenance_reason": None, "fault": None,
        "last_error": None, "instance_uuid": None, "conductor": "ironic-conductor-1", "conductor_group": "",
        "chassis_uuid": None, "owner": None, "lessee": None, "traits": ["CUSTOM_GOLD"], "boot_mode": "uefi",
        "secure_boot": False, "console_enabled": False, "automated_clean": None, "protected": False,
        "retired": False, "reservation": None, "allocation_uuid": None, "shard": None, "parent_node": None,
        "boot_interface": "ipxe", "console_interface": "ipmitool-socat", "deploy_interface": "direct",
        "inspect_interface": "agent", "management_interface": "ipmitool", "network_interface": "neutron",
        "power_interface": "ipmitool", "raid_interface": "no-raid", "rescue_interface": "agent",
        "storage_interface": "noop", "vendor_interface": "ipmitool", "bios_interface": "no-bios",
        "firmware_interface": "no-firmware",
        "properties": {"cpus": 64, "memory_mb": 524288, "local_gb": 1780, "cpu_arch": "x86_64",
                       "capabilities": "boot_mode:uefi"},
        "driver_info": {}, "driver_internal_info": {"agent_url": None, "is_whole_disk_image": True},
        "instance_info": {}, "extra": {}, "clean_step": {}, "deploy_step": {},
        "created_at": "2025-03-04T10:12:00+00:00", "updated_at": "2026-12-21T08:02:11+00:00",
        "provision_updated_at": "2026-11-30T14:20:05+00:00",
        "inspection_started_at": None, "inspection_finished_at": "2025-03-04T11:02:40+00:00",
    }
    base.update(fields)
    return base


NODES = {
    NODE_1: _node(
        NODE_1, "bm-node-01", provision_state="active", power_state="power on", instance_uuid=BM_INSTANCE,
        owner=_PROJECT, console_enabled=True,
        driver_info={"ipmi_address": "10.99.0.11", "ipmi_username": "admin", "ipmi_password": "******",
                     "ipmi_port": 623, "deploy_kernel": "file:///ipa.kernel", "deploy_ramdisk": "file:///ipa.initramfs"},
        instance_info={"image_source": "c2c2c2c2-0000-4000-8000-000000000001", "root_gb": "100",
                       "display_name": "bm-db-01", "capabilities": {"boot_mode": "uefi"},
                       "configdrive": "H4sIAAAAAAAAA+3OMQ6CQBCF4a0p"},
        extra={"rack": "R12", "unit": "U20-21", "asset_tag": "AT-40021"}),
    NODE_2: _node(
        NODE_2, "bm-node-02", driver="redfish", management_interface="redfish", power_interface="redfish",
        console_interface="no-console", vendor_interface="redfish", bios_interface="redfish",
        firmware_interface="redfish", resource_class="baremetal.silver", traits=[],
        driver_info={"redfish_address": "https://10.99.0.12", "redfish_system_id": "/redfish/v1/Systems/1",
                     "redfish_username": "ironic", "redfish_password": "******", "redfish_verify_ca": False},
        properties={"cpus": 48, "memory_mb": 262144, "local_gb": 890, "cpu_arch": "x86_64",
                    "vendor": "hpe"}),
    NODE_3: _node(
        NODE_3, "bm-node-03", provision_state="clean failed", maintenance=True, fault="clean failure",
        maintenance_reason="Cleaning failed: disk /dev/sdb did not erase", conductor="ironic-conductor-2",
        last_error="Agent returned error for clean step {'step': 'erase_devices'}: Failed to erase /dev/sdb.",
        driver_info={"ipmi_address": "bmc-node-03.oob.example.com", "ipmi_username": "root",
                     "ipmi_password": "******", "ipmi_port": 6230},
        properties={"cpus": 32, "memory_mb": 131072, "local_gb": 446, "cpu_arch": "x86_64",
                    "vendor": "supermicro"}, inspection_finished_at=None),
}

INVENTORY_1 = {
    "system_vendor": {"manufacturer": "Dell Inc.", "product_name": "PowerEdge R650", "serial_number": "7XK2PB3",
                      "sku": "SKU=0A9A;ModelName=PowerEdge R650",
                      "firmware": {"vendor": "Dell Inc.", "version": "1.12.1", "build_date": "08/14/2024"}},
    "cpu": {"model_name": "Intel(R) Xeon(R) Gold 6338 CPU @ 2.00GHz", "count": 128, "architecture": "x86_64",
            "frequency": "2000.0000", "flags": ["fpu", "vme", "avx512f"]},
    "memory": {"total": 540000000000, "physical_mb": 524288},
    "disks": [
        {"name": "/dev/sda", "model": "PERC H755 Front", "vendor": "DELL", "size": 960197124096,
         "rotational": False, "serial": "64cd98f0aa11", "wwn": "0x64cd98f0aa1100", "hctl": "0:3:111:0",
         "by_path": "/dev/disk/by-path/pci-0000:51:00.0-scsi-0:3:111:0"},
        {"name": "/dev/nvme0n1", "model": "Dell Ent NVMe P5600 MU U.2 1.6TB", "vendor": None,
         "size": 1600321314816, "rotational": False, "serial": "PHAB1234005K1P6AGN", "wwn": None},
    ],
    "interfaces": [
        {"name": "eno12399", "mac_address": "3c:fd:fe:a0:00:11", "ipv4_address": "10.20.30.41",
         "speed_mbps": 25000, "vendor": "0x8086", "product": "0x159b", "driver": "ice"},
        {"name": "eno12409", "mac_address": "3c:fd:fe:a0:00:12", "ipv4_address": None,
         "speed_mbps": 25000, "vendor": "0x8086", "product": "0x159b", "driver": "ice"},
        {"name": "eno8303", "mac_address": "b0:7b:25:00:00:01", "ipv4_address": None, "speed_mbps": 1000,
         "vendor": "0x14e4", "product": "0x165f", "driver": "tg3"},
    ],
    "boot": {"current_boot_mode": "uefi", "pxe_interface": "3c:fd:fe:a0:00:11"},
    "bmc_address": "10.99.0.11", "bmc_v6address": "::/0", "bmc_mac": "b0:7b:25:00:00:aa",
    "hostname": "bm-node-01",
}
PLUGIN_DATA_1 = {"parsed_lldp": {
    "eno12399": {"switch_system_name": "leaf-r12-a.example.com", "switch_port_id": "Ethernet1/21",
                 "switch_chassis_id": "00:1c:73:aa:bb:01", "switch_port_description": "bm-node-01 nic1"},
    "eno12409": {"switch_system_name": "leaf-r12-b.example.com", "switch_port_id": "Ethernet1/21",
                 "switch_chassis_id": "00:1c:73:aa:bb:02"},
}}
INVENTORY_2 = {
    "system_vendor": {"manufacturer": "HPE", "product_name": "ProLiant DL380 Gen10 Plus",
                      "serial_number": "CZJ1234ABC",
                      "firmware": {"vendor": "HPE", "version": "U46 v2.80", "build_date": "03/07/2024"}},
    "cpu": {"model_name": "Intel(R) Xeon(R) Silver 4314 CPU @ 2.40GHz", "count": 64, "architecture": "x86_64",
            "frequency": "2400"},
    "memory": {"physical_mb": 262144},
    "disks": [{"name": "/dev/sda", "model": "LOGICAL VOLUME", "vendor": "HPE", "size": 960000000000,
               "rotational": False, "serial": "PEYHC0ARH1234"}],
    "interfaces": [{"name": "ens1f0", "mac_address": "88:e9:a4:00:00:21", "speed_mbps": 10000}],
    "bmc_address": "10.99.0.12",
}

PORTS = {
    NODE_1: [
        {"uuid": "e1e1e1e1-0000-4000-8000-000000000011", "address": "3c:fd:fe:a0:00:11", "node_uuid": NODE_1,
         "pxe_enabled": True, "physical_network": "physnet1", "portgroup_uuid": "e2e2e2e2-0000-4000-8000-000000000001",
         "local_link_connection": {"switch_id": "00:1c:73:aa:bb:01", "port_id": "Ethernet1/21",
                                   "switch_info": "leaf-r12-a"},
         "internal_info": {"tenant_vif_port_id": BM_VIF}, "extra": {},
         "is_smartnic": False, "category": None, "name": None},
        {"uuid": "e1e1e1e1-0000-4000-8000-000000000012", "address": "3c:fd:fe:a0:00:12", "node_uuid": NODE_1,
         "pxe_enabled": False, "physical_network": "physnet1", "portgroup_uuid": "e2e2e2e2-0000-4000-8000-000000000001",
         "local_link_connection": {"switch_id": "00:1c:73:aa:bb:02", "port_id": "Ethernet1/21",
                                   "switch_info": "leaf-r12-b"},
         "internal_info": {}, "extra": {}, "is_smartnic": False, "category": None, "name": None},
    ],
    NODE_2: [
        {"uuid": "e1e1e1e1-0000-4000-8000-000000000021", "address": "88:e9:a4:00:00:21", "node_uuid": NODE_2,
         "pxe_enabled": True, "physical_network": "physnet1", "portgroup_uuid": None,
         "local_link_connection": {"switch_id": "00:1c:73:aa:bb:03", "port_id": "Ethernet1/5"},
         "internal_info": {}, "extra": {}, "is_smartnic": False, "category": None, "name": None},
    ],
    NODE_3: [
        {"uuid": "e1e1e1e1-0000-4000-8000-000000000031", "address": "0c:c4:7a:00:00:31", "node_uuid": NODE_3,
         "pxe_enabled": True, "physical_network": None, "portgroup_uuid": None, "local_link_connection": {},
         "internal_info": {}, "extra": {}, "is_smartnic": False, "category": None, "name": None},
    ],
}
PORT_GROUPS = {NODE_1: [{"uuid": "e2e2e2e2-0000-4000-8000-000000000001", "name": "bm-node-01-bond0",
                         "address": "3c:fd:fe:a0:00:11", "node_uuid": NODE_1, "mode": "802.3ad",
                         "standalone_ports_supported": False, "properties": {"miimon": "100"},
                         "internal_info": {"tenant_vif_port_id": BM_VIF},
                         "extra": {}}]}
VIF = {"id": BM_VIF, "network_id": _NET_DB, "status": "ACTIVE", "mac_address": BM_MAC,
       "device_owner": "baremetal:none", "device_id": BM_INSTANCE, "binding:vnic_type": "baremetal",
       "binding:host_id": NODE_1, "fixed_ips": [{"subnet_id": _SUB_DB, "ip_address": BM_IP}]}
CONDUCTORS = {
    "ironic-conductor-1": {"hostname": "ironic-conductor-1", "alive": True, "conductor_group": "",
                           "drivers": ["ipmi", "redfish"], "updated_at": "2026-12-21T08:05:00+00:00"},
    "ironic-conductor-2": {"hostname": "ironic-conductor-2", "alive": False, "conductor_group": "",
                           "drivers": ["ipmi"], "updated_at": "2026-12-20T22:41:00+00:00"},
}
FIRMWARE = {NODE_2: [{"component": "bios", "initial_version": "U46 v2.72", "current_version": "U46 v2.80",
                      "last_version_flashed": "U46 v2.80", "updated_at": "2026-02-11T09:00:00+00:00"},
                     {"component": "bmc", "initial_version": "2.78", "current_version": "2.81",
                      "last_version_flashed": "2.81", "updated_at": "2026-02-11T09:20:00+00:00"}]}
BIOS = {NODE_2: [{"name": "BootMode", "value": "Uefi", "attribute_type": "Enumeration", "read_only": False},
                 {"name": "ProcHyperthreading", "value": "Enabled", "attribute_type": "Enumeration",
                  "read_only": False},
                 {"name": "WorkloadProfile", "value": "Virtualization-MaxPerformance",
                  "attribute_type": "Enumeration", "read_only": False}]}


class MockBackend:
    def reset(self):
        pass

    def nodes(self):
        time.sleep(mock_delay())
        return [sanitise(copy.deepcopy(n)) for n in NODES.values()]

    def _lookup(self, node_id):
        node_id = (node_id or "").lower()
        return next((n for n in NODES.values() if node_id in (n["uuid"], (n["name"] or "").lower())), None)

    def find(self, query):
        time.sleep(mock_delay())
        kind, value = classify(query)
        result = {"query": query, "kind": kind, "nodes": [], "matched_by": {}}

        def add(node, reason):
            if node["uuid"] not in result["matched_by"]:
                result["nodes"].append(sanitise(copy.deepcopy(node)))
                result["matched_by"][node["uuid"]] = reason

        if kind in ("uuid", "name") and self._lookup(value):
            add(self._lookup(value), "node UUID" if kind == "uuid" else "node name")
        if kind == "uuid" and not result["nodes"]:
            for n in NODES.values():
                if n["instance_uuid"] == value:
                    add(n, "instance UUID")
        if kind == "mac":
            for uuid, ports in PORTS.items():
                if any(p["address"] == value for p in ports):
                    add(NODES[uuid], f"port MAC {value}")
        if kind in ("address", "name") and not result["nodes"]:
            for n in NODES.values():
                if ((bmc(n) or {}).get("host") or "").lower() == value.lower():
                    add(n, f"BMC address {value}")
        return result

    def by_instance(self, server_id):
        return next((n["uuid"] for n in NODES.values() if n["instance_uuid"] == server_id), None)

    def node(self, node_id):
        time.sleep(mock_delay())
        found = self._lookup(node_id)
        if found is None:
            return None
        uuid = found["uuid"]
        ports = copy.deepcopy(PORTS.get(uuid, []))
        groups = copy.deepcopy(PORT_GROUPS.get(uuid, []))
        for p in ports + groups:
            vif = (p.get("internal_info") or {}).get("tenant_vif_port_id")
            p["vif"] = copy.deepcopy(VIF) if vif == VIF["id"] else None
        inventory, plugin, source, notes = None, None, None, []
        if uuid == NODE_1:
            inventory, plugin, source = INVENTORY_1, PLUGIN_DATA_1, "ironic"
        elif uuid == NODE_2:
            inventory, source = INVENTORY_2, "inspector"
        else:
            notes.append("No hardware inventory: the node hasn't been inspected, or the inspection data isn't "
                         "stored (Ironic: Not Found). The hardware below comes from the node's properties.")
        instance = None
        if found["instance_uuid"]:
            instance = {"id": BM_INSTANCE, "name": "bm-db-01", "status": "ACTIVE", "project_id": _PROJECT,
                        "project_name": "web-team", "flavor": "bm.gold", "addresses": [BM_IP]}
        warnings = []
        if uuid == NODE_3:
            warnings.append("Conductor unavailable: demo: ironic-conductor-2 has not reported for 10 hours")
        return {
            "node": sanitise(copy.deepcopy(found)), "ports": ports, "port_groups": groups,
            "conductor": None if uuid == NODE_3 else copy.deepcopy(CONDUCTORS.get(found["conductor"])),
            "chassis": None, "inventory": copy.deepcopy(inventory), "plugin_data": copy.deepcopy(plugin),
            "inventory_source": source, "firmware": copy.deepcopy(FIRMWARE.get(uuid)),
            "bios": copy.deepcopy(BIOS.get(uuid)), "volume_connectors": [], "volume_targets": [],
            "instance": instance, "networks": {_NET_DB: "db-net"} if uuid == NODE_1 else {},
            "warnings": warnings, "notes": notes,
        }


__all__ = ["MockBackend", "InvalidQuery", "NODES", "NODE_1", "NODE_2", "NODE_3", "BM_INSTANCE", "BM_VIF",
           "BM_MAC", "BM_IP", "INVENTORY_1"]
