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

"""Data model for the usage tool: aggregates → hypervisors → instances, and flavors.

Ported from the standalone ``hypervisor_usage.py`` report. A snapshot is the
collected data plus when it was collected; everything the pages show is
derived from it.
"""

from __future__ import annotations

import dataclasses
import functools
import re

# Hypervisors in no aggregate, matching the aggregates tool's default group.
UNASSIGNED = "unassigned"
NO_TYPE = "(no type)"  # flavors whose name has no "<type>." prefix


@dataclasses.dataclass
class Instance:
    id: str
    name: str
    status: str
    flavor_name: str
    vcpus: int | None
    ram_mb: int | None
    disk_gb: int | None
    project_id: str
    project_name: str
    launched_at: str | None  # ISO 8601 UTC from Nova; None if never launched


@dataclasses.dataclass
class Hypervisor:
    name: str
    host: str | None
    hypervisor_type: str | None
    state: str | None
    status: str | None
    disabled_reason: str | None = None  # the compute service's, when it is disabled
    instances: list[Instance] = dataclasses.field(default_factory=list)
    # From the Placement VCPU inventory; None if unavailable (e.g. Ironic).
    vcpus_physical: int | None = None  # total - reserved
    cpu_allocation_ratio: float | None = None
    host_ip: str | None = None
    # From SNMP (osviz.snmp.KernelProbe); kernel_address is None when it wasn't asked
    # (SNMP off, or an Ironic node). kernel_history is osviz.kernel_history's entries, oldest first.
    kernel_address: str | None = None
    kernel: str | None = None
    sys_descr: str | None = None
    kernel_error: str | None = None
    kernel_history: list[dict] = dataclasses.field(default_factory=list)

    @property
    def kernel_changed(self) -> bool:
        return len(self.kernel_history) > 1

    @property
    def vcpus_used(self) -> int:
        return sum(i.vcpus or 0 for i in self.instances)

    @property
    def vcpu_limit(self) -> float | None:
        if self.vcpus_physical is None or self.cpu_allocation_ratio is None:
            return None
        return self.vcpus_physical * self.cpu_allocation_ratio

    @property
    def over_vcpu_limit(self) -> bool:
        limit = self.vcpu_limit
        return limit is not None and self.vcpus_used > limit


@dataclasses.dataclass
class Aggregate:
    name: str
    availability_zone: str | None
    hypervisors: list[Hypervisor]
    synthetic: bool = False  # the UNASSIGNED group, not a real Nova aggregate
    slug: str = ""           # URL segment, unique within a snapshot

    @property
    def instance_count(self) -> int:
        return sum(len(h.instances) for h in self.hypervisors)

    @property
    def vcpus_used(self) -> int:
        return sum(h.vcpus_used for h in self.hypervisors)

    @property
    def over_count(self) -> int:
        return sum(h.over_vcpu_limit for h in self.hypervisors)


@dataclasses.dataclass
class Snapshot:
    aggregates: list[Aggregate]  # sorted by name, UNASSIGNED last
    unplaced: list[Instance]     # instances not on any hypervisor
    collected_at: float          # time.time() of collection
    cloud: str
    region: str | None
    from_cache: bool = False
    warnings: list[str] = dataclasses.field(default_factory=list)

    @property
    def hypervisors(self) -> list[Hypervisor]:
        """Every hypervisor once, though it may be in several aggregates."""
        return list({hv.name: hv for a in self.aggregates for hv in a.hypervisors}.values())

    @property
    def kernels_known(self) -> bool:
        """SNMP was asked for at least one hypervisor's kernel (it is configured)."""
        return any(hv.kernel_address for hv in self.hypervisors)

    def kernel_versions(self) -> list[tuple[str, int]]:
        """``[(kernel version, hypervisor count)]`` currently reported, in version order."""
        counts: dict[str, int] = {}
        for hv in self.hypervisors:
            if hv.kernel:
                counts[hv.kernel] = counts.get(hv.kernel, 0) + 1
        return sorted(counts.items(), key=lambda kv: version_key(kv[0]))

    def aggregate(self, slug: str) -> Aggregate | None:
        return next((a for a in self.aggregates if a.slug == slug), None)

    @functools.cached_property
    def _hypervisor_slugs(self) -> dict[str, str]:
        """Hypervisor name -> unique URL slug (computed once per snapshot, not cached to disk)."""
        names = sorted({hv.name for a in self.aggregates for hv in a.hypervisors}, key=str.lower)
        slugs, seen = {}, {}
        for name in names:
            base = slugify(name)
            seen[base] = seen.get(base, 0) + 1
            slugs[name] = base if seen[base] == 1 else f"{base}-{seen[base]}"
        return slugs

    def hypervisor_slug(self, name: str | None) -> str | None:
        return self._hypervisor_slugs.get(name) if name else None

    def hypervisor_by_slug(self, slug: str) -> Hypervisor | None:
        name = next((n for n, s in self._hypervisor_slugs.items() if s == slug), None)
        return next((hv for hv in self.hypervisors if hv.name == name), None) if name else None

    def aggregates_of(self, hv: Hypervisor) -> list[Aggregate]:
        return [a for a in self.aggregates if any(h.name == hv.name for h in a.hypervisors)]


def version_key(version: str) -> list:
    """Sort key putting "6.8.0-48-generic" after "6.8.0-9-generic" (numbers compared as numbers)."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", version) if p]


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "item"


def assign_slugs(items, name=lambda item: item.name) -> None:
    """Give each item a unique ``slug`` (stable for a given set of names)."""
    seen: dict[str, int] = {}
    for item in items:
        base = slugify(name(item))
        seen[base] = seen.get(base, 0) + 1
        item.slug = base if seen[base] == 1 else f"{base}-{seen[base]}"


# ---------------------------------------------------------------------------
# Flavors
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class FlavorGroup:
    name: str
    vcpus: int | None
    ram_mb: int | None
    disk_gb: int | None
    instances: list[tuple[Instance, str | None]]  # (instance, hypervisor name)

    @property
    def vcpus_used(self) -> int:
        return sum(i.vcpus or 0 for i, _ in self.instances)


@dataclasses.dataclass
class FlavorType:
    name: str
    flavors: list[FlavorGroup]  # in vCPU order
    slug: str = ""

    @property
    def instances(self) -> list[tuple[Instance, str | None]]:
        return [pair for f in self.flavors for pair in f.instances]

    @property
    def vcpus_used(self) -> int:
        return sum(f.vcpus_used for f in self.flavors)


def flavor_type(name: str) -> str:
    """The <type> of a <type>.<size> flavor name."""
    prefix, dot, _ = name.partition(".")
    return prefix if dot and prefix else NO_TYPE


def group_by_flavor(snapshot: Snapshot) -> list[FlavorType]:
    """Every instance, grouped by flavor type, then by flavor in vCPU order.

    A flavor is keyed by name and specs, so one that was redefined under the
    same name, or deleted since (unknown specs), gets a group of its own.
    """
    placed = [(i, hv.name) for hv in snapshot.hypervisors for i in hv.instances]
    flavors: dict[tuple, FlavorGroup] = {}
    for instance, hv_name in placed + [(i, None) for i in snapshot.unplaced]:
        key = (instance.flavor_name, instance.vcpus, instance.ram_mb, instance.disk_gb)
        if key not in flavors:
            flavors[key] = FlavorGroup(*key, instances=[])
        flavors[key].instances.append((instance, hv_name))

    def none_last(value):
        return (value is None, value or 0)

    types: dict[str, FlavorType] = {}
    for flavor in flavors.values():
        flavor.instances.sort(key=lambda pair: (pair[0].name.lower(), pair[0].id))
        type_name = flavor_type(flavor.name)
        types.setdefault(type_name, FlavorType(type_name, [])).flavors.append(flavor)
    for t in types.values():
        t.flavors.sort(
            key=lambda f: (none_last(f.vcpus), none_last(f.ram_mb), none_last(f.disk_gb), f.name.lower())
        )
    result = sorted(types.values(), key=lambda t: (t.name == NO_TYPE, t.name.lower()))
    assign_slugs(result)
    return result


def flavor_summary(instances: list[Instance]) -> list[dict]:
    """Instances counted by flavor (name + specs), in vCPU then RAM order."""
    groups: dict[tuple, dict] = {}
    for i in instances:
        key = (i.flavor_name, i.vcpus, i.ram_mb, i.disk_gb)
        g = groups.setdefault(key, {"name": i.flavor_name, "vcpus": i.vcpus, "ram_mb": i.ram_mb,
                                    "disk_gb": i.disk_gb, "count": 0, "vcpus_used": 0})
        g["count"] += 1
        g["vcpus_used"] += i.vcpus or 0

    def none_last(value):
        return (value is None, value or 0)

    return sorted(groups.values(), key=lambda g: (none_last(g["vcpus"]), none_last(g["ram_mb"]),
                                                  g["name"].lower()))
