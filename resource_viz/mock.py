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

"""Static demo inventory with the same shape as :class:`ResourceBackend` output.

Enabled with ``OSVIZ_MOCK=1``. It covers the cases the UI handles: names
that only sort right numerically (compute-2 before compute-10), a nearly full
and an overcommitted hypervisor, a down and a disabled one, a GPU host with
nested vGPU providers, an Ironic node with a custom resource class, a shared
storage provider with no hypervisor, a hypervisor with no resource provider,
and a provider whose inventory couldn't be read.

The instance lists (each hypervisor name's link) include the instance tool's
demo instances, so their links open there: ``app`` on compute-1, the other
``app`` on compute-2 and ``web-01`` on compute-3.
"""

import copy
import time

from instance_viz.mock import _APP_A, _APP_B, _WEB01
from osviz import mock_delay


def _uuid(n):
    return f"9c9c9c9c-0000-4000-8000-{n:012d}"


def _inv(total, reserved=0, ratio=1.0, max_unit=None):
    return {"total": total, "reserved": reserved, "min_unit": 1, "max_unit": max_unit or total,
            "step_size": 1, "allocation_ratio": ratio}


def _compute(n, name, vcpus=64, vcpu_used=40, ram_gb=512, ram_used_gb=300, disk=1800, disk_used=700,
             cpu_ratio=4.0, ram_ratio=1.0):
    return {
        "uuid": _uuid(n), "name": name, "parent_provider_uuid": None, "root_provider_uuid": _uuid(n),
        "generation": 10 + n,
        "inventories": {"VCPU": _inv(vcpus, 2, cpu_ratio, vcpus),
                        "MEMORY_MB": _inv(ram_gb * 1024, 4096, ram_ratio),
                        "DISK_GB": _inv(disk, 0, 1.0)},
        "usages": {"VCPU": vcpu_used, "MEMORY_MB": ram_used_gb * 1024, "DISK_GB": disk_used},
        "error": None,
    }


def _child(n, parent, name, inventories, usages):
    return {"uuid": _uuid(n), "name": name, "parent_provider_uuid": parent, "root_provider_uuid": parent,
            "generation": 3, "inventories": inventories, "usages": usages, "error": None}


def _hv(n, host, state="up", status="enabled", reason=None, hv_type="QEMU"):
    return {"id": _uuid(n), "hypervisor_hostname": f"{host}.example.com", "state": state, "status": status,
            "hypervisor_type": hv_type, "host_ip": f"10.10.1.{n}",
            "service": {"host": host, "disabled_reason": reason}}


def inventory():
    gpu = _compute(20, "gpu-01.example.com", vcpus=96, vcpu_used=48, ram_gb=1024, ram_used_gb=512)
    providers = [
        _compute(1, "compute-1.example.com"),
        _compute(2, "compute-2.example.com", vcpu_used=215, ram_used_gb=490),  # nearly full
        _compute(3, "compute-3.example.com", vcpu_used=280, ram_used_gb=530, ram_ratio=1.5),  # over capacity
        _compute(10, "compute-10.example.com", vcpu_used=0, ram_used_gb=0, disk_used=0),
        _compute(11, "compute-11.example.com", vcpu_used=120),
        _compute(12, "compute-12.example.com", vcpu_used=64),
        gpu,
        _child(21, gpu["uuid"], "gpu-01.example.com_pci_0000_3b_00_0",
               {"VGPU": _inv(8, 0, 1.0, 1)}, {"VGPU": 6}),
        _child(22, gpu["uuid"], "gpu-01.example.com_pci_0000_86_00_0",
               {"VGPU": _inv(8, 0, 1.0, 1)}, {"VGPU": 8}),
        {"uuid": _uuid(30), "name": "8f1e2d3c-ironic-node-0001", "parent_provider_uuid": None,
         "root_provider_uuid": _uuid(30), "generation": 4,
         "inventories": {"CUSTOM_BAREMETAL_GOLD": _inv(1)}, "usages": {"CUSTOM_BAREMETAL_GOLD": 1}, "error": None},
        {"uuid": _uuid(40), "name": "ceph-shared-pool", "parent_provider_uuid": None,
         "root_provider_uuid": _uuid(40), "generation": 2,
         "inventories": {"DISK_GB": _inv(200000, 1000, 1.0, 20000)}, "usages": {"DISK_GB": 86000}, "error": None},
        {"uuid": _uuid(13), "name": "compute-13.example.com", "parent_provider_uuid": None,
         "root_provider_uuid": _uuid(13), "generation": 1, "inventories": {}, "usages": {},
         "error": "HttpException: 503: Service Unavailable"},
    ]
    hypervisors = [
        _hv(1, "compute-1"), _hv(2, "compute-2"), _hv(3, "compute-3"),
        _hv(10, "compute-10", status="disabled", reason="hardware maintenance"),
        _hv(11, "compute-11", state="down"),
        _hv(12, "compute-12"), _hv(13, "compute-13"), _hv(20, "gpu-01"),
        _hv(30, "ironic-conductor-1", hv_type="ironic") | {"hypervisor_hostname": "8f1e2d3c-ironic-node-0001"},
        _hv(50, "compute-50"),  # no resource provider
    ]
    return {"providers": providers, "hypervisors": hypervisors,
            "warnings": ["Could not read the inventory or usage of 1 resource provider(s): compute-13.example.com"]}


IMAGE_UBUNTU, IMAGE_GONE = "1a2b3c4d-0000-4000-8000-0000000000aa", "1a2b3c4d-0000-4000-8000-0000000000bb"
IMAGES = {IMAGE_UBUNTU: "ubuntu-24.04", IMAGE_GONE: None}  # None: deleted, so only the ID is known


def _server(sid, name, host, nets, status="ACTIVE", image=IMAGE_UBUNTU, flavor="m1.large"):
    return {"id": sid, "name": name, "status": status, "OS-EXT-SRV-ATTR:host": host,
            "addresses": {net: [{"addr": a, "version": 6 if ":" in a else 4} for a in addrs]
                          for net, addrs in nets.items()},
            "image": {"id": image} if image else "", "flavor": {"original_name": flavor}}


def _extra(n, host, nets=None, **kw):
    nets = {"app-net": [f"10.20.1.{n}"]} if nets is None else nets
    return _server(f"c0c0c0c0-0000-4000-8000-{n:012d}", f"worker-{n:02d}", host, nets, **kw)


SERVERS = {
    "compute-1": [_server(_APP_A, "app", "compute-1", {"app-net": ["10.20.0.8"]}),
                  _extra(1, "compute-1"), _extra(2, "compute-1", status="ERROR", nets={})],
    "compute-2": [_server(_APP_B, "app", "compute-2", {"db-net": ["10.20.0.8"]}, status="SHUTOFF"),
                  *(_extra(n, "compute-2", flavor="m1.xlarge") for n in range(3, 9))],
    "compute-3": [_server(_WEB01, "web-01", "compute-3",
                          {"app-net": ["10.10.0.15", "fd00:10::15", "203.0.113.40"], "db-net": ["10.30.0.21"]},
                          image=None),
                  _extra(9, "compute-3", image=IMAGE_GONE)],
    "gpu-01": [_extra(n, "gpu-01", flavor="g1.vgpu") for n in range(10, 14)],
}


class MockBackend:
    fetched_at = None

    def inventory(self, refresh=False):
        time.sleep(mock_delay())
        if refresh or self.fetched_at is None:
            self.fetched_at = time.time()
        return dict(copy.deepcopy(inventory()), fetched_at=self.fetched_at)

    def instances(self, host, refresh=False):
        time.sleep(mock_delay())
        servers = copy.deepcopy(SERVERS.get(host, []))
        images = {i: IMAGES[i] for i in {(s["image"] or {}).get("id") for s in servers} - {None}}
        warnings = ["Could not read the name of 1 image(s), so their IDs are shown: 404 Not Found"] \
            if IMAGE_GONE in images else []
        if refresh or self.fetched_at is None:
            self.fetched_at = time.time()
        return {"host": host, "servers": servers, "images": images, "warnings": warnings,
                "fetched_at": self.fetched_at}

    def reset(self):
        pass
