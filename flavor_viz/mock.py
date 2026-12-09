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

"""Static demo flavours with the same shape as :class:`FlavorBackend` output.

Enabled with ``OSVIZ_MOCK=1``. The aggregates and hypervisors are the
aggregate tool's demo ones (``ssd-hosts`` with ``ssd=true``, ``gpu-a100``
with ``gpu=a100`` and ``pinned=true``, compute-07/08 in no aggregate), so:

* ``m1.*``: no aggregate requirements, every hypervisor
* ``r5.*``: ``ssd=true``, the ssd-hosts hypervisors
* ``c2.*``: ``pinned=true`` (plus ``hw:`` specs the filter ignores)
* ``gpu.a100``: ``gpu=a100``; ``gpu.any``: ``<or> a100 <or> h100``; ``gpu.h100``:
  ``gpu=h100``, which no aggregate has, so no hypervisor
* private: ``r5.2xlarge`` (two projects), ``c2.8xlarge`` (no project yet) and
  the whole ``hpc`` type (one project, plus one whose name Keystone doesn't
  give); ``m1.legacy`` is disabled
* special cases: ``tiny`` (no dot), ``g1.vgpu.large`` (two dots), ``bm-gold``
* instance counts mostly by name (as from microversion 2.47), ``m1.legacy``'s
  by ID (an older server record), and 3 on a deleted flavour
"""

import copy
import time

from aggregate_viz.mock import _INVENTORY as AGGREGATES
from instance_viz.mock import PROJECTS
from osviz import mock_delay

SCOPE = "aggregate_instance_extra_specs"


_WEB, _BATCH = list(PROJECTS)
_GONE = "0d0d0d0d0d0d4d0d8d0d0d0d0d0d0d0d"  # a project Keystone no longer has


def _flavor(n, name, vcpus, ram_gb, disk, specs=None, public=True, disabled=False, ephemeral=0, swap=0,
            description=None, access=()):
    extra = {} if public else {"access_project_ids": list(access)}
    return extra | {"id": f"f1a0{n:04d}-0000-4000-8000-{n:012d}", "name": name, "vcpus": vcpus,
            "ram": int(ram_gb * 1024), "disk": disk, "swap": swap, "OS-FLV-EXT-DATA:ephemeral": ephemeral,
            "os-flavor-access:is_public": public, "OS-FLV-DISABLED:disabled": disabled,
            "rxtx_factor": 1.0, "description": description, "extra_specs": specs or {}}


SSD = {f"{SCOPE}:ssd": "true"}
PINNED = {f"{SCOPE}:pinned": "true", "hw:cpu_policy": "dedicated", "hw:cpu_thread_policy": "prefer"}

FLAVORS = [
    _flavor(1, "m1.tiny", 1, 0.5, 1),
    _flavor(2, "m1.small", 1, 2, 20),
    _flavor(3, "m1.medium", 2, 4, 40),
    _flavor(4, "m1.large", 4, 8, 80),
    _flavor(5, "m1.xlarge", 8, 16, 160),
    _flavor(6, "m1.legacy", 2, 2, 10, disabled=True, description="Kept for old instances"),
    _flavor(10, "c2.large", 4, 8, 40, PINNED),
    _flavor(11, "c2.xlarge", 8, 16, 40, PINNED),
    _flavor(12, "c2.4xlarge", 32, 64, 40, PINNED, ephemeral=200),
    _flavor(13, "c2.8xlarge", 64, 128, 40, PINNED, public=False, description="Waiting for a project"),
    _flavor(50, "hpc.large", 32, 256, 100, PINNED, public=False, access=(_BATCH,)),
    _flavor(51, "hpc.xlarge", 64, 512, 100, PINNED, public=False, access=(_BATCH, _GONE)),
    _flavor(20, "r5.large", 2, 16, 40, SSD),
    _flavor(21, "r5.xlarge", 4, 32, 80, SSD),
    _flavor(22, "r5.2xlarge", 8, 64, 160, SSD, public=False, swap=4096, access=(_WEB, _BATCH)),
    _flavor(30, "gpu.a100", 16, 128, 200, {f"{SCOPE}:gpu": "a100", "resources:PGPU": "1"}),
    _flavor(31, "gpu.any", 8, 64, 100, {f"{SCOPE}:gpu": "<or> a100 <or> h100"}),
    _flavor(32, "gpu.h100", 16, 128, 200, {f"{SCOPE}:gpu": "h100"}),  # no aggregate has it
    _flavor(40, "tiny", 1, 0.25, 0, description="Boot from volume only"),
    _flavor(41, "g1.vgpu.large", 8, 32, 80, {f"{SCOPE}:gpu": "a100", "resources:VGPU": "1"}),
    _flavor(42, "bm-gold", 64, 512, 1800, {"resources:CUSTOM_BAREMETAL_GOLD": "1", "resources:VCPU": "0",
                                           "resources:MEMORY_MB": "0", "resources:DISK_GB": "0"}),
]


_BY_NAME = {"m1.tiny": 4, "m1.small": 12, "m1.medium": 23, "m1.large": 17, "m1.xlarge": 5,
            "c2.large": 6, "c2.xlarge": 3, "c2.4xlarge": 1, "hpc.large": 2, "r5.large": 8, "r5.xlarge": 4,
            "r5.2xlarge": 2, "gpu.a100": 3, "gpu.any": 1, "tiny": 9, "g1.vgpu.large": 2,
            "m1.retired": 3}  # m1.retired: a deleted flavour
_BY_ID = {FLAVORS[5]["id"]: 2}  # m1.legacy, from servers that give the flavour's ID
INSTANCE_COUNTS = {"by_id": _BY_ID, "by_name": _BY_NAME,
                   "total": sum(_BY_NAME.values()) + sum(_BY_ID.values())}


def inventory():
    return {"flavors": FLAVORS, "aggregates": AGGREGATES["aggregates"],
            "hypervisors": AGGREGATES["hypervisors"], "projects": dict(PROJECTS),
            "instance_counts": INSTANCE_COUNTS, "warnings": []}


class MockBackend:
    def reset(self):
        pass

    fetched_at = None

    def inventory(self, refresh=False):
        time.sleep(mock_delay())
        if refresh or self.fetched_at is None:
            self.fetched_at = time.time()
        return dict(copy.deepcopy(inventory()), fetched_at=self.fetched_at)
