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

"""Static demo inventory with the same shape as :class:`AggregateBackend` output.

Enabled with ``OSVIZ_MOCK=1``. It covers the cases the UI handles:
a host in two aggregates, a down hypervisor, a disabled one with a reason,
an aggregate host with no hypervisor, an empty aggregate, hypervisors that
are in no aggregate, and two hosts that are in more than one aggregate.
"""

import copy
import time

from osviz import mock_delay

_TS = "2026-10-01T09:30:00.000000"


def _hv(n, host, state="up", status="enabled", vcpus=64, used=32, ram_gb=512, ram_used_gb=256,
        disk=1800, disk_used=600, servers=4, reason=None):
    return {
        "id": f"7a7a7a7a-0000-4000-8000-{n:012d}",
        "hypervisor_hostname": f"{host}.example.com",
        "hypervisor_type": "QEMU", "hypervisor_version": 8002000,
        "host_ip": f"10.10.0.{n}",
        "state": state, "status": status,
        "service": {"host": host, "id": f"5c5c5c5c-0000-4000-8000-{n:012d}", "disabled_reason": reason},
        "vcpus": vcpus, "vcpus_used": used,
        "memory_mb": ram_gb * 1024, "memory_mb_used": ram_used_gb * 1024,
        "free_ram_mb": (ram_gb - ram_used_gb) * 1024,
        "local_gb": disk, "local_gb_used": disk_used, "free_disk_gb": disk - disk_used,
        "disk_available_least": disk - disk_used - 50,
        "running_vms": servers, "current_workload": 0,
        "cpu_info": {"arch": "x86_64", "model": "Icelake-Server", "vendor": "Intel",
                     "topology": {"cells": 2, "sockets": 2, "cores": 16, "threads": 2}},
        "servers": [{"name": f"{host}-vm{i}", "uuid": f"5e5e5e5e-{n:04d}-4000-8000-{i:012d}"}
                    for i in range(1, servers + 1)],
    }


def _svc(n, host, zone="nova", state="up", status="enabled", reason=None):
    return {"id": f"5c5c5c5c-0000-4000-8000-{n:012d}", "binary": "nova-compute", "host": host,
            "zone": zone, "state": state, "status": status, "disabled_reason": reason,
            "forced_down": False, "updated_at": _TS}


_INVENTORY = {
    "aggregates": [
        {"id": 1, "uuid": "a9a9a9a9-0000-4000-8000-000000000001", "name": "ssd-hosts",
         "availability_zone": "nova", "hosts": ["compute-01", "compute-02", "compute-03"],
         "metadata": {"availability_zone": "nova", "ssd": "true"},
         "created_at": _TS, "updated_at": None, "deleted": False, "deleted_at": None},
        {"id": 2, "uuid": "a9a9a9a9-0000-4000-8000-000000000002", "name": "gpu-a100",
         "availability_zone": "gpu", "hosts": ["gpu-01", "gpu-02", "gpu-99"],
         "metadata": {"availability_zone": "gpu", "gpu": "a100", "pinned": "true"},
         "created_at": _TS, "updated_at": _TS, "deleted": False, "deleted_at": None},
        {"id": 3, "uuid": "a9a9a9a9-0000-4000-8000-000000000003", "name": "maintenance",
         "availability_zone": None, "hosts": ["compute-03", "gpu-02"],
         "metadata": {"filter_tenant_id": "9c1f0e4b6a2d4f0e8b1a3c5d7e9f1a2b"},
         "created_at": _TS, "updated_at": _TS, "deleted": False, "deleted_at": None},
        {"id": 4, "uuid": "a9a9a9a9-0000-4000-8000-000000000004", "name": "new-rack-b",
         "availability_zone": None, "hosts": [], "metadata": {},
         "created_at": _TS, "updated_at": None, "deleted": False, "deleted_at": None},
    ],
    "hypervisors": [
        _hv(1, "compute-01", used=58, ram_used_gb=470, servers=12),
        _hv(2, "compute-02", used=20, ram_used_gb=160, servers=5),
        _hv(3, "compute-03", status="disabled", used=0, ram_used_gb=0, disk_used=0, servers=0,
            reason="Memory DIMM replacement, ticket OPS-4412"),
        _hv(11, "gpu-01", vcpus=128, used=96, ram_gb=1024, ram_used_gb=768, servers=3),
        _hv(12, "gpu-02", state="down", vcpus=128, used=0, ram_gb=1024, ram_used_gb=0, servers=0),
        _hv(21, "compute-07", used=8, ram_used_gb=64, servers=2),
        _hv(22, "compute-08", vcpus=48, used=46, ram_gb=384, ram_used_gb=372, disk_used=1750, servers=9),
    ],
    "services": [
        _svc(1, "compute-01"), _svc(2, "compute-02"),
        _svc(3, "compute-03", status="disabled", reason="Memory DIMM replacement, ticket OPS-4412"),
        _svc(11, "gpu-01", zone="gpu"), _svc(12, "gpu-02", zone="gpu", state="down"),
        _svc(21, "compute-07"), _svc(22, "compute-08"),
    ],
    "microversion": "2.87",
    "kernels": None,  # filled in below from _KERNELS
    "warnings": [],
}

# SNMP sysDescr.0 kernel releases by hypervisor number; gpu-02 (12) is down, so it doesn't answer.
_KERNELS = {1: "6.8.0-48-generic", 2: "6.8.0-48-generic", 3: "6.8.0-45-generic", 11: "5.15.0-125-generic",
            12: None, 21: "6.8.0-48-generic", 22: "6.8.0-48-generic"}
_DAY = 86400
_NOW = 1793000000.0  # 2026-10-26, a fixed "now" for the demo history


def _descr(node, release):
    return f"Linux {node} {release} #1-Ubuntu SMP PREEMPT_DYNAMIC x86_64"


def _entry(node, release, first_days_ago, last_days_ago):
    return {"kernel": release, "sys_descr": _descr(node, release),
            "first_seen": _NOW - first_days_ago * _DAY, "last_seen": _NOW - last_days_ago * _DAY}


# The demo kernel history (osviz.kernel_history shape), by hypervisor name: compute-02 and compute-08
# were upgraded, gpu-02 was last seen before it went down. The usage tool's demo reuses it.
KERNEL_HISTORY = {
    "compute-01.example.com": [_entry("compute-01", "6.8.0-48-generic", 40, 0)],
    "compute-02.example.com": [_entry("compute-02", "6.8.0-40-generic", 90, 61),
                               _entry("compute-02", "6.8.0-45-generic", 60, 12),
                               _entry("compute-02", "6.8.0-48-generic", 11, 0)],
    "compute-03.example.com": [_entry("compute-03", "6.8.0-45-generic", 60, 0)],
    "gpu-01.example.com": [_entry("gpu-01", "5.15.0-125-generic", 30, 0)],
    "gpu-02.example.com": [_entry("gpu-02", "5.15.0-122-generic", 80, 3)],
    "compute-07.example.com": [_entry("compute-07", "6.8.0-48-generic", 11, 0)],
    "compute-08.example.com": [_entry("compute-08", "6.8.0-45-generic", 70, 9),
                               _entry("compute-08", "6.8.0-48-generic", 8, 0)],
}


def _kernel(hv, release):
    address, node = hv["host_ip"], hv["service"]["host"]
    history = copy.deepcopy(KERNEL_HISTORY.get(hv["hypervisor_hostname"], []))
    if release is None:
        return {"address": address, "sys_descr": None, "kernel": None, "history": history,
                "error": "no answer within 1 s × 2 (agent down, UDP blocked or wrong community)"}
    return {"address": address, "kernel": release, "error": None, "sys_descr": _descr(node, release),
            "history": history}


_INVENTORY["kernels"] = {hv["id"]: _kernel(hv, _KERNELS[int(hv["id"][-12:])]) for hv in _INVENTORY["hypervisors"]}


class MockBackend:
    def reset(self):
        pass

    fetched_at = None

    def inventory(self, refresh=False):
        time.sleep(mock_delay())
        if refresh or self.fetched_at is None:
            self.fetched_at = time.time()
        return dict(copy.deepcopy(_INVENTORY), fetched_at=self.fetched_at)
