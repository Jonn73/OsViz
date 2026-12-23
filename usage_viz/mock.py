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

"""Demo usage snapshot for ``OSVIZ_MOCK=1``.

Covers an oversubscribed hypervisor (shaded red), one with no Placement data,
a hypervisor in two aggregates, the ``unassigned`` group, a deleted flavor,
a flavor with no type prefix, and instances that are not on any hypervisor.
Kernel versions and their history are the aggregates tool's demo ones (by
hypervisor name): two hypervisors changed kernel, and gpu-02 doesn't answer.
"""

import copy
import itertools
import threading
import time

from aggregate_viz.mock import _INVENTORY as _AGGREGATES
from osviz import mock_delay

from .model import UNASSIGNED, Aggregate, Hypervisor, Instance, Snapshot, assign_slugs

_PROJECTS = [
    ("1a2b3c4d5e6f40718293a4b5c6d7e8f9", "web-team"),
    ("2b3c4d5e6f7a40818293a4b5c6d7e8f0", "ml-research"),
    ("3c4d5e6f7a8b40918293a4b5c6d7e8f1", "ops"),
]
_FLAVORS = {
    "m1.small": (1, 2048, 20), "m1.medium": (2, 4096, 40), "m1.large": (4, 8192, 80),
    "m1.xlarge": (8, 16384, 160), "c2.xlarge": (8, 16384, 40), "g1.a100-1": (16, 65536, 200),
    "tiny": (1, 512, 1), "9f8e7d6c-5b4a-4321-8fed-cba987654321 (deleted)": (None, None, None),
}
_counter = itertools.count(1)


def _instances(prefix, flavor, count, status="ACTIVE", project=0, launched=True):
    vcpus, ram, disk = _FLAVORS[flavor]
    pid, pname = _PROJECTS[project]
    out = []
    for _ in range(count):
        n = next(_counter)
        out.append(Instance(
            id=f"5e5e5e5e-0000-4000-8000-{n:012d}", name=f"{prefix}-{n:02d}", status=status,
            flavor_name=flavor, vcpus=vcpus, ram_mb=ram, disk_gb=disk,
            project_id=pid, project_name=pname,
            launched_at=f"2026-09-{(n % 28) + 1:02d}T{n % 24:02d}:15:00.000000" if launched else None,
        ))
    return out


# The aggregates tool's demo hypervisors and their SNMP results, by hypervisor name.
_SNMP = {hv["hypervisor_hostname"]: (hv["host_ip"], _AGGREGATES["kernels"][hv["id"]])
         for hv in _AGGREGATES["hypervisors"]}


def _hv(name, state="up", status="enabled", physical=32, ratio=4.0, instances=(), reason=None):
    full = f"{name}.example.com"
    ip, k = _SNMP.get(full, (None, {}))
    return Hypervisor(name=full, host=name, hypervisor_type="QEMU", state=state,
                      status=status, disabled_reason=reason, instances=sorted(instances, key=lambda i: (i.name.lower(), i.id)),
                      vcpus_physical=physical, cpu_allocation_ratio=ratio, host_ip=ip,
                      kernel_address=k.get("address"), kernel=k.get("kernel"), sys_descr=k.get("sys_descr"),
                      kernel_error=k.get("error"), kernel_history=copy.deepcopy(k.get("history") or []))


def build_snapshot(collected_at=None):
    global _counter
    _counter = itertools.count(1)
    c01 = _hv("compute-01", physical=16, ratio=1.0,   # 20 vCPUs allocated > limit 16: shaded red
              instances=_instances("web", "m1.large", 3) + _instances("web", "m1.xlarge", 1))
    c02 = _hv("compute-02", instances=_instances("api", "m1.medium", 6) + _instances("db", "c2.xlarge", 2, project=2))
    c03 = _hv("compute-03", status="disabled", reason="Memory DIMM replacement, ticket OPS-4412")
    g01 = _hv("gpu-01", physical=64, ratio=1.0, instances=_instances("train", "g1.a100-1", 3, project=1))
    g02 = _hv("gpu-02", state="down", physical=64, ratio=1.0,
              instances=_instances("train", "g1.a100-1", 1, status="SHUTOFF", project=1))
    c07 = _hv("compute-07", physical=None, ratio=None,   # no Placement inventory
              instances=_instances("legacy", "9f8e7d6c-5b4a-4321-8fed-cba987654321 (deleted)", 2, project=2))
    c08 = _hv("compute-08", physical=48, ratio=2.0,
              instances=_instances("batch", "m1.small", 5) + _instances("probe", "tiny", 2, project=2))
    aggregates = [
        Aggregate("gpu-a100", "gpu", [g01, g02]),
        Aggregate("maintenance", None, [c03, g02]),
        Aggregate("ssd-hosts", "nova", [c01, c02, c03]),
        Aggregate(UNASSIGNED, None, [c07, c08], synthetic=True),
    ]
    assign_slugs(aggregates)
    unplaced = (_instances("build", "m1.small", 2, status="ERROR", launched=False)
                + _instances("archive", "m1.large", 1, status="SHELVED_OFFLOADED"))
    collected_at = time.time() - 300 if collected_at is None else collected_at
    return Snapshot(aggregates, unplaced, collected_at, cloud="demo", region=None, from_cache=True,
                    warnings=["No Placement resource provider for hypervisor 'compute-07.example.com'"])


class MockBackend:
    """Same interface as UsageBackend. With ``delay`` (default ``OSVIZ_MOCK_DELAY``)
    a "collection" takes that many seconds, so the collecting page can be seen;
    with no delay, data is always ready."""

    def __init__(self, delay=None):
        self.delay = mock_delay() if delay is None else delay
        self._ready_at = None if self.delay else 0.0  # when the current "collection" finishes
        self._lock = threading.Lock()

    def reset(self):
        pass

    def cached(self):
        if self._ready_at is None or time.time() < self._ready_at:
            return None
        return build_snapshot(self._ready_at or None)

    def running(self):
        return self._ready_at is not None and time.time() < self._ready_at

    def status(self, since=0.0, asked=0.0):
        snap = self.cached()
        if snap and snap.collected_at >= since:
            return {"state": "ready", "collected_at": snap.collected_at}
        return {"state": "running" if self.running() else "idle"}

    def start(self, since=0.0, asked=0.0):
        with self._lock:
            state = self.status(since, asked)
            if state["state"] == "idle":
                self._ready_at = time.time() + self.delay
                state = self.status(since, asked) if not self.delay else {"state": "running"}
            return state

    def snapshot(self, refresh=False):
        if refresh or self.cached() is None:
            self.start(time.time() if refresh else 0.0)
            time.sleep(max((self._ready_at or 0) - time.time(), 0))
        return self.cached()
