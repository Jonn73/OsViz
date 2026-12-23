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

"""OpenStack data shared by every tool, cached in files that all workers share.

Several tools need the same expensive listings: every hypervisor, aggregate
and compute service, every server in every project, the flavours and the
Placement inventories. Each is a *dataset*, fetched once and kept in
``<cache dir>/shared-<cloud>[-<region>]-<name>.json`` for ``ttl_minutes``, so
whichever tool asks first pays for it and the others (in any gunicorn worker)
reuse it. The usage tool's background collection fetches all of them, so the
other tools' pages are usually served from the cache.

Datasets hold plain JSON with OpenStack API key names (see
:func:`osviz.client.to_plain`)::

    hypervisors  {"microversion": "2.87", "hypervisors": [...]}   # at most 2.87, with_servers from 2.53
    aggregates   [{"id", "name", "availability_zone", "hosts", "metadata", ...}]
    services     [nova-compute services]
    servers      [every server, all projects, details]
    projects     {project id: name}
    flavors      [flavours, public and private, with "extra_specs" and (private ones) "access_project_ids"]
    placement    [{"uuid", "name", "parent_provider_uuid", "root_provider_uuid", "generation",
                   "inventories": {...}, "usages": {...}, "error"}]

:meth:`SharedData.get` returns a :class:`Dataset` (``value``, ``fetched_at``,
``warnings``), fetching it when the cached copy is stale or older than
``since`` (a refresh). A file lock per dataset lets one worker fetch while the
others wait for its result. A failed fetch raises and caches nothing. If the
cache directory can't be used, each worker keeps the datasets in memory and
:func:`cache_problem` says why (added to the dataset's warnings).

``OSVIZ_CACHE_MINUTES`` (or the older ``OSVIZ_USAGE_CACHE_MINUTES``) sets the
lifetime (default 15; 0 = until refreshed); ``OSVIZ_CACHE_DIR`` the directory.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import fcntl
import json
import logging
import os
import re
import tempfile
import threading
import time

from .client import to_plain

log = logging.getLogger(__name__)

VERSION = 1  # bump when a dataset's shape changes
DEFAULT_TTL_MINUTES = 15

# Nova removed vcpus/memory/disk/running_vms from the hypervisor API in 2.88,
# and with_servers needs 2.53. Ask for at most 2.87 to keep the usage figures.
HYPERVISOR_MICROVERSION = "2.87"
WITH_SERVERS_MICROVERSION = (2, 53)
# Extra specs come with the flavour list from 2.61.
EXTRA_SPECS_MICROVERSION = "2.61"
# Placement 1.14 adds parent_provider_uuid and root_provider_uuid (nested providers).
PLACEMENT_MICROVERSION = "1.14"
WORKERS = 8  # concurrent per-item requests (flavour access, Placement providers)


def ttl_minutes() -> float:
    """``OSVIZ_CACHE_MINUTES``, else ``OSVIZ_USAGE_CACHE_MINUTES``, else 15."""
    value = os.environ.get("OSVIZ_CACHE_MINUTES") or os.environ.get("OSVIZ_USAGE_CACHE_MINUTES")
    return float(value) if value else DEFAULT_TTL_MINUTES


def default_cache_dir() -> str:
    """OSVIZ_CACHE_DIR, systemd's CacheDirectory= ($CACHE_DIRECTORY), or ~/.cache/osviz."""
    if os.environ.get("OSVIZ_CACHE_DIR"):
        return os.environ["OSVIZ_CACHE_DIR"]
    if os.environ.get("CACHE_DIRECTORY"):
        return os.environ["CACHE_DIRECTORY"].split(":")[0]
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "osviz")


def cache_problem(directory) -> str | None:
    """Why the cache directory can't be used by this process, or None.

    The usual cause is running without the systemd unit's CacheDirectory=:
    the cache then defaults to ~/.cache/osviz, and the osviz user's home
    (/opt/osviz) is owned by root and read-only under ProtectSystem=strict.
    """
    import grp
    import pwd

    try:
        os.makedirs(directory, exist_ok=True)
        error = None if os.access(directory, os.W_OK | os.X_OK) else "not writable"
    except OSError as e:
        error = e.strerror or str(e)
    if error is None:
        return None
    user = pwd.getpwuid(os.geteuid()).pw_name
    groups = []
    for gid in dict.fromkeys([os.getegid(), *os.getgroups()]):
        try:
            groups.append(grp.getgrgid(gid).gr_name)
        except KeyError:
            groups.append(str(gid))
    return (f"Cache directory {directory} can't be used by user {user!r} "
            f"(groups: {', '.join(groups)}): {error}. Each worker is caching in memory instead. "
            f"Run under the osviz systemd unit (CacheDirectory=osviz creates /var/cache/osviz owned "
            f"by the service user), or set OSVIZ_CACHE_DIR to a directory owned by {user!r}.")


def slugify(text) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "default"


@contextlib.contextmanager
def locked(path):
    """Exclusive ``flock`` on path (created if needed), held for the block."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def write_json(path, data, prefix=".osviz-"):
    """Write data to path atomically, readable only by the owner."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------------
# Fetchers: conn -> (value, warnings)
# ---------------------------------------------------------------------------


def _version_tuple(value):
    major, _, minor = str(value).partition(".")
    return int(major), int(minor or 0)


def hypervisor_microversion(conn):
    """The highest compute microversion up to 2.87 that the cloud supports, or None."""
    from openstack import utils

    return utils.maximum_supported_microversion(conn.compute, HYPERVISOR_MICROVERSION)


def fetch_hypervisors(conn):
    microversion = hypervisor_microversion(conn)
    query = {"details": True}
    if microversion:
        query["microversion"] = microversion
        if _version_tuple(microversion) >= WITH_SERVERS_MICROVERSION:
            query["with_servers"] = True
    return {"microversion": microversion,
            "hypervisors": [to_plain(h) for h in conn.compute.hypervisors(**query)]}, []


def fetch_aggregates(conn):
    return [to_plain(a) for a in conn.compute.aggregates()], []


def fetch_services(conn):
    return [to_plain(s) for s in conn.compute.services(binary="nova-compute")], []


def fetch_servers(conn):
    return [to_plain(s) for s in conn.compute.servers(details=True, all_projects=True)], []


def fetch_projects(conn):
    return {p.id: p.name for p in conn.identity.projects()}, []


def _flavor_access(conn, flavor_id):
    try:
        return [a.get("tenant_id") for a in conn.compute.get_flavor_access(flavor_id)], None
    except Exception as exc:  # noqa: BLE001 - one flavour's access list shouldn't hide the rest
        log.info("Access list of flavour %s unavailable: %s", flavor_id, exc)
        return None, exc


def fetch_flavors(conn):
    """Public and private flavours with extra specs; private ones get ``access_project_ids``.

    ``is_public="None"`` lists both (admin only). At 2.61+ the list carries
    extra specs, so they are only fetched separately on older clouds (else
    every flavour without extra specs would cost a call). Each private
    flavour costs one ``os-flavor-access`` call, ``WORKERS`` at a time.
    """
    from openstack import utils

    listed = utils.supports_microversion(conn.compute, EXTRA_SPECS_MICROVERSION)
    flavors = [to_plain(f) for f in conn.compute.flavors(details=True, is_public="None",
                                                         get_extra_specs=not listed)]
    private = [f for f in flavors if f.get("os-flavor-access:is_public") is False]
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        answers = list(pool.map(lambda f: _flavor_access(conn, f["id"]), private))
    failed = []
    for flavor, (ids, exc) in zip(private, answers):
        flavor["access_project_ids"] = ids
        if exc is not None:
            failed.append((flavor.get("name"), exc))
    warnings = []
    if failed:
        warnings.append(f"Could not read which projects may use {len(failed)} private flavour(s) "
                        f"({', '.join(sorted(n or '?' for n, _ in failed)[:10])}): {failed[0][1]}")
    return flavors, warnings


def _placement_get(conn, path):
    """GET a Placement path and return the JSON body, raising the SDK's exception on an error status."""
    from openstack import exceptions

    response = conn.placement.get(path, microversion=PLACEMENT_MICROVERSION)
    exceptions.raise_from_response(response)
    return response.json()


def _provider(conn, rp):
    uuid = rp["uuid"]
    out = {key: rp.get(key) for key in ("uuid", "name", "parent_provider_uuid", "root_provider_uuid",
                                        "generation")}
    out.update(inventories={}, usages={}, error=None)
    try:
        out["inventories"] = _placement_get(conn, f"/resource_providers/{uuid}/inventories").get("inventories") or {}
        out["usages"] = _placement_get(conn, f"/resource_providers/{uuid}/usages").get("usages") or {}
    except Exception as exc:  # noqa: BLE001 - one unreadable provider shouldn't hide the rest
        log.info("Placement provider %s (%s) unreadable: %s", rp.get("name"), uuid, exc)
        out["error"] = str(exc)
    return out


def fetch_placement(conn):
    """Every resource provider with its inventories and usages (two requests each, ``WORKERS`` at a time)."""
    listed = _placement_get(conn, "/resource_providers").get("resource_providers") or []
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        providers = list(pool.map(lambda rp: _provider(conn, rp), listed))
    unreadable = [p["name"] for p in providers if p["error"]]
    warnings = []
    if unreadable:
        warnings.append(f"Could not read the inventory or usage of {len(unreadable)} resource provider(s): "
                        + ", ".join(sorted(unreadable)[:10]) + ("…" if len(unreadable) > 10 else ""))
    return providers, warnings


FETCHERS = {
    "hypervisors": fetch_hypervisors,
    "aggregates": fetch_aggregates,
    "services": fetch_services,
    "servers": fetch_servers,
    "projects": fetch_projects,
    "flavors": fetch_flavors,
    "placement": fetch_placement,
}


def _count(value):
    if isinstance(value, dict) and "hypervisors" in value:
        value = value["hypervisors"]
    return len(value) if hasattr(value, "__len__") else "?"


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Dataset:
    value: object
    fetched_at: float
    warnings: list = dataclasses.field(default_factory=list)


class SharedData:
    """The datasets of one client's cloud, cached in files shared by every worker and tool."""

    def __init__(self, client, cache_dir=None, ttl=None, clock=time.time, fetchers=None):
        self.client = client
        self.cache_dir = cache_dir or default_cache_dir()
        self.ttl_minutes = ttl_minutes() if ttl is None else ttl
        self.clock = clock
        self.fetchers = dict(FETCHERS, **(fetchers or {}))
        self._memo = {}     # path -> (mtime_ns, Dataset): skip re-parsing an unchanged file
        self._memory = {}   # (cloud, region, name) -> Dataset, when the directory is unusable
        self._locks = {}    # name -> threading.Lock for the in-memory fallback
        self._guard = threading.Lock()
        problem = cache_problem(self.cache_dir)
        if problem:
            log.error("%s", problem)

    def path(self, cloud, region, name):
        scope = slugify(f"{cloud}-{region}" if region else cloud)
        return os.path.join(self.cache_dir, f"shared-{scope}-{name}.json")

    def fresh(self, dataset, since=0.0):
        if dataset is None or dataset.fetched_at < since:
            return False
        return not self.ttl_minutes or self.clock() - dataset.fetched_at <= self.ttl_minutes * 60

    def _read(self, path, cloud, region, name):
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            return None
        memo = self._memo.get(path)
        if memo and memo[0] == mtime:
            return memo[1]
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if (data.get("version"), data.get("cloud"), data.get("region"), data.get("name")) != (
                    VERSION, cloud, region, name):
                return None
            dataset = Dataset(data["value"], float(data["fetched_at"]), list(data.get("warnings") or []))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("Ignoring unreadable cache file %s: %s", path, exc)
            return None
        self._memo[path] = (mtime, dataset)
        return dataset

    def _fetch(self, name):
        fetched_at = self.clock()
        out = {}
        with self.client.timed(f"shared {name}", lambda: f"{_count(out.get('value'))} item(s)"):
            out["value"], warnings = self.fetchers[name](self.client.conn)
        return Dataset(out["value"], fetched_at, list(warnings))

    def peek(self, name):
        """The cached dataset if it is fresh, else None. Never contacts OpenStack."""
        cloud, region = self.client.describe()
        if cache_problem(self.cache_dir):
            dataset = self._memory.get((cloud, region, name))
        else:
            dataset = self._read(self.path(cloud, region, name), cloud, region, name)
        return dataset if self.fresh(dataset) else None

    def get(self, name, since=0.0) -> Dataset:
        """The dataset, fetched now if the cached copy is stale or older than ``since``."""
        if name not in self.fetchers:
            raise KeyError(name)
        cloud, region = self.client.describe()
        problem = cache_problem(self.cache_dir)
        if problem:
            with self._guard:
                lock = self._locks.setdefault(name, threading.Lock())
            with lock:
                dataset = self._memory.get((cloud, region, name))
                if not self.fresh(dataset, since):
                    dataset = self._fetch(name)
                    dataset.warnings.insert(0, problem)
                    self._memory[(cloud, region, name)] = dataset
                return dataset
        path = self.path(cloud, region, name)
        dataset = self._read(path, cloud, region, name)
        if self.fresh(dataset, since):
            return dataset
        with locked(path + ".lock"):
            # Another worker may have fetched it while this one waited for the lock.
            dataset = self._read(path, cloud, region, name)
            if self.fresh(dataset, since):
                return dataset
            dataset = self._fetch(name)
            try:
                write_json(path, {"version": VERSION, "cloud": cloud, "region": region, "name": name,
                                  "fetched_at": dataset.fetched_at, "warnings": dataset.warnings,
                                  "value": dataset.value}, prefix=".shared-")
            except OSError as exc:
                log.warning("Could not write cache file %s: %s", path, exc)
            return dataset


def for_client(client) -> SharedData:
    """The :class:`SharedData` of a client (one per client, so every tool's backend shares it)."""
    shared = getattr(client, "_osviz_shared", None)
    if shared is None:
        shared = SharedData(client)
        try:
            client._osviz_shared = shared
        except AttributeError:
            pass
    return shared
