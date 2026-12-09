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

"""Collect hypervisor usage from Nova, Placement and Keystone, with a shared file cache.

Collecting means listing every server in every project, every hypervisor and
its Placement VCPU inventory, so a large cloud takes a while. The raw
listings are the datasets every tool shares (:mod:`osviz.shared`), so a
collection also fills the cache the aggregates, flavours and resource tools
read, and reuses what they fetched. The snapshot built from them is cached
in a JSON file (shared by all gunicorn workers, kept across restarts)
for ``ttl_minutes``, and a file lock makes sure only one worker queries
OpenStack at a time while the others wait for its result. If the cache
directory isn't writable, each worker caches in memory instead and the pages
say why (see :func:`cache_problem`).

Ported from the standalone ``hypervisor_usage.py`` report.
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import fcntl
import json
import logging
import os
import tempfile
import threading
import time

from osviz.client import Backend
from osviz.shared import cache_problem, default_cache_dir  # noqa: F401 - re-exported

from .model import UNASSIGNED, Aggregate, Hypervisor, Instance, Snapshot, assign_slugs, slugify

log = logging.getLogger(__name__)

CACHE_VERSION = 3  # bump when the cached data's shape changes
DEFAULT_TTL_MINUTES = 15


def _attr(obj, key):
    """Read a field from either an SDK resource or a plain dict."""
    if obj is None:
        return None
    if isinstance(obj, dict) and not hasattr(obj, "_body"):
        return obj.get(key)
    return getattr(obj, key, None)


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------


def flavor_details(server_flavor, flavors: dict):
    """Return (name, vcpus, ram_mb, disk_gb) for a server's flavor.

    Compute API >= 2.47 embeds the flavor in the server record. Older clouds
    only return a flavor ID, which is looked up in ``flavors`` (id -> flavour
    dict; it may have been deleted).
    """
    # Only embedded flavors carry original_name. Don't test id (the SDK copies
    # original_name into it) or vcpus (it defaults missing numbers to 0).
    original_name = _attr(server_flavor, "original_name")
    if original_name:
        return (
            original_name,
            _attr(server_flavor, "vcpus"),
            _attr(server_flavor, "ram"),
            _attr(server_flavor, "disk"),
        )

    flavor_id = _attr(server_flavor, "id")
    if not flavor_id:
        return ("unknown", None, None, None)
    flavor = flavors.get(str(flavor_id))
    if flavor is None:
        return (f"{flavor_id} (deleted)", None, None, None)
    return (flavor.get("name"), flavor.get("vcpus"), flavor.get("ram"), flavor.get("disk"))


def load_vcpu_inventory(providers, hypervisors: list[tuple[str, Hypervisor]], warn) -> None:
    """Set each hypervisor's physical vCPUs and allocation ratio from Placement.

    providers is the shared ``placement`` dataset; hypervisors is
    [(hypervisor id, Hypervisor)]. Nova names each compute node's resource
    provider after the hypervisor and gives it the same UUID. Failures only
    lose the oversubscription highlighting.
    """
    by_id = {rp["uuid"]: rp for rp in providers}
    by_name = {rp["name"]: rp for rp in providers}
    for hv_id, hv in hypervisors:
        rp = by_id.get(str(hv_id)) or by_name.get(hv.name)
        if rp is None:
            warn(f"No Placement resource provider for hypervisor {hv.name!r}")
            continue
        if rp.get("error"):
            warn(f"Could not read the VCPU inventory of {hv.name!r}: {rp['error']}")
            continue
        inventory = (rp.get("inventories") or {}).get("VCPU")
        if not inventory:
            continue  # no VCPU inventory, e.g. an Ironic node
        hv.vcpus_physical = (inventory.get("total") or 0) - (inventory.get("reserved") or 0)
        hv.cpu_allocation_ratio = inventory.get("allocation_ratio")


def load_kernels(probe, hypervisors: list[tuple[dict, Hypervisor]], warn) -> None:
    """Set each hypervisor's kernel version and history from SNMP (no-op when SNMP is off).

    hypervisors is [(API-name dict for the probe, Hypervisor)].
    """
    kernels = probe.lookup([d for d, _ in hypervisors])
    if not kernels:
        return
    for w in kernels.get("warnings") or []:
        warn(w)
    results = kernels.get("results") or {}
    for d, hv in hypervisors:
        r = results.get(d["id"])
        if r:
            hv.kernel_address, hv.kernel, hv.sys_descr = r.get("address"), r.get("kernel"), r.get("sys_descr")
            hv.kernel_error, hv.kernel_history = r.get("error"), list(r.get("history") or [])


def collect(shared, warn, probe=None, since=0.0) -> tuple[list[Aggregate], list[Instance], float]:
    """Gather hypervisors, their instances and aggregates (and kernel versions, with a ``probe``).

    ``shared`` is the :class:`osviz.shared.SharedData` every tool uses: each
    dataset is fetched if the cached copy is stale or older than ``since``.
    Returns the aggregates sorted by name (hypervisors not in any aggregate
    are put in a trailing UNASSIGNED group), the instances that could not be
    matched to a hypervisor (e.g. never scheduled or shelved-offloaded), and
    when the oldest dataset used was fetched.
    """
    used = []

    def get(name, optional=None):
        try:
            dataset = shared.get(name, since)
        except Exception as e:  # noqa: BLE001 - optional datasets only lose some detail
            if optional is None:
                raise
            warn(f"{optional}: {e}")
            return None
        used.append(dataset)
        for w in dataset.warnings:
            warn(w)
        return dataset.value

    projects = get("projects", "Could not list projects, so project names are blank") or {}

    hypervisors: dict[str, Hypervisor] = {}
    by_host: dict[str, list[Hypervisor]] = collections.defaultdict(list)
    with_ids: list[tuple[str, Hypervisor]] = []
    for_probe: list[tuple[dict, Hypervisor]] = []
    for h in get("hypervisors")["hypervisors"]:
        service = h.get("service") or {}
        host = service.get("host")
        hv = Hypervisor(
            name=h.get("hypervisor_hostname"),
            host=host,
            hypervisor_type=h.get("hypervisor_type"),
            state=h.get("state"),
            status=h.get("status"),
            disabled_reason=service.get("disabled_reason"),
            host_ip=h.get("host_ip"),
        )
        hypervisors[hv.name] = hv
        with_ids.append((h.get("id"), hv))
        for_probe.append(({"id": h.get("id"), "hypervisor_hostname": hv.name, "host_ip": hv.host_ip,
                           "hypervisor_type": hv.hypervisor_type, "service": {"host": host}}, hv))
        if host:
            by_host[host].append(hv)
    providers = get("placement", "Could not list Placement resource providers, so vCPU limits aren't shown")
    if providers is not None:
        load_vcpu_inventory(providers, with_ids, warn)
    if probe is not None:
        load_kernels(probe, for_probe, warn)

    servers = get("servers")
    flavors = {}
    if any(not _attr(s.get("flavor"), "original_name") and _attr(s.get("flavor"), "id") for s in servers):
        # Clouds before compute 2.47 only give the flavour's ID.
        listed = get("flavors", "Could not list flavours, so some instances' sizes are unknown") or []
        flavors = {str(f.get("id")): f for f in listed}
    unplaced: list[Instance] = []
    for s in servers:
        flavor_name, vcpus, ram, disk = flavor_details(s.get("flavor"), flavors)
        project_id = s.get("tenant_id") or s.get("project_id") or ""
        instance = Instance(
            id=s.get("id"),
            name=s.get("name") or "",
            status=s.get("status") or "UNKNOWN",
            flavor_name=flavor_name,
            vcpus=vcpus,
            ram_mb=ram,
            disk_gb=disk,
            project_id=project_id,
            project_name=projects.get(project_id, ""),
            launched_at=s.get("OS-SRV-USG:launched_at"),
        )
        hv = hypervisors.get(s.get("OS-EXT-SRV-ATTR:hypervisor_hostname"))
        compute_host = s.get("OS-EXT-SRV-ATTR:host")
        if hv is None and len(by_host.get(compute_host, [])) == 1:
            hv = by_host[compute_host][0]
        if hv is None:
            unplaced.append(instance)
        else:
            hv.instances.append(instance)

    def by_name(i):
        return (i.name.lower(), i.id)

    for hv in hypervisors.values():
        hv.instances.sort(key=by_name)
    unplaced.sort(key=by_name)

    aggregates = []
    in_aggregate = set()
    for agg in get("aggregates"):
        members = []
        for host in agg.get("hosts") or []:
            if host not in by_host:
                warn(f"Aggregate {agg.get('name')!r} lists host {host!r}, which has no hypervisor")
            members.extend(by_host.get(host, []))
        in_aggregate.update(hv.name for hv in members)
        members.sort(key=lambda hv: hv.name.lower())
        aggregates.append(Aggregate(agg.get("name"), agg.get("availability_zone"), members))
    aggregates.sort(key=lambda a: a.name.lower())

    leftover = sorted(
        (hv for hv in hypervisors.values() if hv.name not in in_aggregate),
        key=lambda hv: hv.name.lower(),
    )
    if leftover:
        aggregates.append(Aggregate(UNASSIGNED, None, leftover, synthetic=True))

    return aggregates, unplaced, min(d.fetched_at for d in used)


# ---------------------------------------------------------------------------
# Cache file
# ---------------------------------------------------------------------------


def save_cache(path, snapshot: Snapshot) -> None:
    """Write the snapshot to path atomically, readable only by the owner."""
    # A hypervisor can be in several aggregates: store it once, refer by name.
    data = {
        "version": CACHE_VERSION,
        "cloud": snapshot.cloud,
        "region": snapshot.region,
        "collected_at": snapshot.collected_at,
        "warnings": snapshot.warnings,
        "hypervisors": [dataclasses.asdict(hv) for hv in snapshot.hypervisors],
        "aggregates": [
            {
                "name": agg.name,
                "availability_zone": agg.availability_zone,
                "synthetic": agg.synthetic,
                "hypervisors": [hv.name for hv in agg.hypervisors],
            }
            for agg in snapshot.aggregates
        ],
        "unplaced": [dataclasses.asdict(i) for i in snapshot.unplaced],
    }
    directory = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".usage-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
    except OSError as e:
        log.warning("Could not write usage cache %s: %s", path, e)


def load_cache(path, cloud, region) -> Snapshot | None:
    """Return the snapshot in path, or None if missing, unreadable or for another cloud."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("Ignoring unreadable usage cache %s: %s", path, e)
        return None

    try:
        if data["version"] != CACHE_VERSION:
            log.info("Usage cache %s is from another version, ignoring it", path)
            return None
        if (data["cloud"], data["region"]) != (cloud, region):
            log.info("Usage cache %s is for cloud %r region %r, ignoring it",
                     path, data["cloud"], data["region"])
            return None
        hypervisors = {}
        for h in data["hypervisors"]:
            instances = [Instance(**i) for i in h.pop("instances")]
            hypervisors[h["name"]] = Hypervisor(**h, instances=instances)
        aggregates = [
            Aggregate(a["name"], a["availability_zone"], [hypervisors[n] for n in a["hypervisors"]],
                      synthetic=a.get("synthetic", False))
            for a in data["aggregates"]
        ]
        assign_slugs(aggregates)
        return Snapshot(
            aggregates=aggregates,
            unplaced=[Instance(**i) for i in data["unplaced"]],
            collected_at=float(data["collected_at"]),
            cloud=cloud,
            region=region,
            from_cache=True,
            warnings=list(data.get("warnings") or []),
        )
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        log.warning("Ignoring malformed usage cache %s: %r", path, e)
        return None


@contextlib.contextmanager
def _locked(path):
    """Exclusive lock on path (created if needed), held for the block."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _lock_held(path) -> bool:
    """Whether any process (or thread) currently holds the lock on path."""
    try:
        with open(path, "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
            return False
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Backend
# ---------------------------------------------------------------------------


class UsageBackend(Backend):
    """Hypervisor usage snapshots for the shared connection's cloud. Needs admin.

    Web requests never wait for a collection: :meth:`cached` returns fresh data
    or None, :meth:`start` launches a background collection (unless one is
    already running in any worker, which the file lock shows), and
    :meth:`status` reports ``ready`` / ``running`` / ``error`` / ``idle``.
    Failures are written next to the cache so every worker can report them.
    """

    def __init__(self, client, cache_dir=None, ttl_minutes=DEFAULT_TTL_MINUTES, probe=None):
        super().__init__(client)
        if probe is None:
            from osviz.snmp import KernelProbe

            probe = KernelProbe.shared()
        self.probe = probe
        self.cache_dir = cache_dir or default_cache_dir()
        self.ttl_minutes = ttl_minutes
        self._memo = None  # (path, mtime, snapshot): skip re-parsing an unchanged file
        self._memory = None  # fallback cache when the directory is unusable
        self._memory_error = None  # fallback error record {"at", "message"}
        self._memory_lock = threading.Lock()
        self._thread = None  # this worker's background collection, if any
        self._thread_lock = threading.Lock()
        problem = cache_problem(self.cache_dir)
        if problem:
            log.error("%s", problem)

    def cache_path(self, cloud, region):
        name = slugify(f"{cloud}-{region}" if region else cloud)
        return os.path.join(self.cache_dir, f"usage-{name}.json")

    def _where(self):
        """(cloud, region, cache path, cache problem or None) for the current config."""
        cloud, region = self.client.describe()
        return cloud, region, self.cache_path(cloud, region), cache_problem(self.cache_dir)

    def _fresh(self, snapshot):
        age = time.time() - snapshot.collected_at
        return not self.ttl_minutes or age <= self.ttl_minutes * 60

    def _read(self, path, cloud, region):
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            return None
        if self._memo and self._memo[:2] == (path, mtime):
            return self._memo[2]
        snapshot = load_cache(path, cloud, region)
        if snapshot:
            self._memo = (path, mtime, snapshot)
        return snapshot

    # -- errors, shared between workers --------------------------------------

    @staticmethod
    def _error_path(path):
        return path[: -len(".json")] + ".error.json"

    def _last_error(self):
        cloud, region, path, problem = self._where()
        if problem:
            return self._memory_error
        try:
            with open(self._error_path(path), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _record_error(self, message):
        record = {"at": time.time(), "message": message}
        cloud, region, path, problem = self._where()
        if problem:
            self._memory_error = record
            return
        try:
            with open(self._error_path(path), "w", encoding="utf-8") as f:
                json.dump(record, f)
        except OSError as e:
            log.warning("Could not record usage collection error: %s", e)

    # -- collection ----------------------------------------------------------

    def _collect(self, cloud, region, since=0.0, extra_warnings=()) -> Snapshot:
        warnings = list(extra_warnings)

        def warn(msg):
            if msg not in warnings:
                log.warning("%s", msg)
                warnings.append(msg)

        result = {}
        with self.timed("usage", lambda: f"{len(result.get('aggregates', []))} aggregate group(s)"):
            result["aggregates"], unplaced, collected_at = collect(self.shared, warn, self.probe, since)
        aggregates = result["aggregates"]
        assign_slugs(aggregates)
        return Snapshot(aggregates, unplaced, collected_at, cloud, region, warnings=warnings)

    def _refresh(self, since) -> Snapshot:
        """Collect now (blocking) unless fresh data collected at or after ``since`` exists."""
        cloud, region, path, problem = self._where()
        if problem:  # per-worker memory fallback
            with self._memory_lock:
                snap = self._memory
                if (snap and (snap.cloud, snap.region) == (cloud, region) and self._fresh(snap)
                        and snap.collected_at >= since):
                    return snap
                self._memory = self._collect(cloud, region, since, extra_warnings=[problem])
                self._memory_error = None
                return self._memory
        with _locked(path + ".lock"):
            # Another worker may have collected while this one waited for the lock.
            snap = self._read(path, cloud, region)
            if snap and self._fresh(snap) and snap.collected_at >= since:
                return snap
            snap = self._collect(cloud, region, since)
            save_cache(path, snap)
            self._memo = None
            with contextlib.suppress(OSError):
                os.remove(self._error_path(path))
            return snap

    def _background(self, since):
        try:
            self._refresh(since)
        except Exception as exc:  # noqa: BLE001 - reported to the waiting page
            log.exception("Usage collection failed")
            self.reset()
            self._record_error(f"OpenStack query failed: {exc}")

    # -- the interface the web views use -------------------------------------

    def cached(self) -> Snapshot | None:
        """Fresh data if there is any, without contacting OpenStack."""
        cloud, region, path, problem = self._where()
        snap = self._memory if problem else self._read(path, cloud, region)
        if snap and (snap.cloud, snap.region) == (cloud, region) and self._fresh(snap):
            return snap
        return None

    def running(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        cloud, region, path, problem = self._where()
        return not problem and _lock_held(path + ".lock")

    def status(self, since=0.0, asked=0.0) -> dict:
        """``ready`` once fresh data collected at or after ``since`` exists, ``running``
        while any worker collects, ``error`` if a collection failed after ``asked``,
        else ``idle``."""
        snap = self.cached()
        if snap and snap.collected_at >= since:
            return {"state": "ready", "collected_at": snap.collected_at}
        if self.running():
            return {"state": "running"}
        error = self._last_error()
        if error and error.get("at", 0) >= asked:
            return {"state": "error", "error": error.get("message", "Collection failed.")}
        return {"state": "idle"}

    def start(self, since=0.0, asked=0.0) -> dict:
        """Make sure a collection is under way unless the data is ready or failed; return the status."""
        with self._thread_lock:
            state = self.status(since, asked)
            if state["state"] != "idle":
                return state
            self._thread = threading.Thread(target=self._background, args=(since,),
                                            name="usage-collect", daemon=True)
            self._thread.start()
            return {"state": "running"}

    def snapshot(self, refresh=False) -> Snapshot:
        """Blocking: fresh cached data, else collect now (``refresh`` always collects)."""
        if not refresh:
            snap = self.cached()
            if snap:
                return snap
        return self._refresh(time.time() if refresh else 0.0)
