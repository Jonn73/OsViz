"""Static demo flavours with the same shape as :class:`FlavorBackend` output.

Enabled with ``OSVIZ_MOCK=1``. The aggregates and hypervisors are the
aggregate tool's demo ones (``ssd-hosts`` with ``ssd=true``, ``gpu-a100``
with ``gpu=a100`` and ``pinned=true``, compute-07/08 in no aggregate), so:

* ``m1.*``: no aggregate requirements, every hypervisor
* ``r5.*``: ``ssd=true``, the ssd-hosts hypervisors
* ``c2.*``: ``pinned=true`` (plus ``hw:`` specs the filter ignores)
* ``gpu.a100``: ``gpu=a100``; ``gpu.any``: ``<or> a100 <or> h100``; ``gpu.h100``:
  ``gpu=h100``, which no aggregate has, so no hypervisor
* ``r5.2xlarge`` is private, ``m1.legacy`` disabled
* special cases: ``tiny`` (no dot), ``g1.vgpu.large`` (two dots), ``bm-gold``
"""

import copy
import time

from aggregate_viz.mock import _INVENTORY as AGGREGATES
from osviz import mock_delay

SCOPE = "aggregate_instance_extra_specs"


def _flavor(n, name, vcpus, ram_gb, disk, specs=None, public=True, disabled=False, ephemeral=0, swap=0,
            description=None):
    return {"id": f"f1a0{n:04d}-0000-4000-8000-{n:012d}", "name": name, "vcpus": vcpus,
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
    _flavor(20, "r5.large", 2, 16, 40, SSD),
    _flavor(21, "r5.xlarge", 4, 32, 80, SSD),
    _flavor(22, "r5.2xlarge", 8, 64, 160, SSD, public=False, swap=4096),
    _flavor(30, "gpu.a100", 16, 128, 200, {f"{SCOPE}:gpu": "a100", "resources:PGPU": "1"}),
    _flavor(31, "gpu.any", 8, 64, 100, {f"{SCOPE}:gpu": "<or> a100 <or> h100"}),
    _flavor(32, "gpu.h100", 16, 128, 200, {f"{SCOPE}:gpu": "h100"}),  # no aggregate has it
    _flavor(40, "tiny", 1, 0.25, 0, description="Boot from volume only"),
    _flavor(41, "g1.vgpu.large", 8, 32, 80, {f"{SCOPE}:gpu": "a100", "resources:VGPU": "1"}),
    _flavor(42, "bm-gold", 64, 512, 1800, {"resources:CUSTOM_BAREMETAL_GOLD": "1", "resources:VCPU": "0",
                                           "resources:MEMORY_MB": "0", "resources:DISK_GB": "0"}),
]


def inventory():
    return {"flavors": FLAVORS, "aggregates": AGGREGATES["aggregates"],
            "hypervisors": AGGREGATES["hypervisors"], "warnings": []}


class MockBackend:
    def reset(self):
        pass

    def inventory(self):
        time.sleep(mock_delay())
        return copy.deepcopy(inventory())
