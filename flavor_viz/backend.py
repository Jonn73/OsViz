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

"""Nova flavours (with extra specs), host aggregates and hypervisors, from the shared cache.

The inventory comes from the datasets every tool shares (:mod:`osviz.shared`:
``flavors``, ``servers``, ``projects``, ``aggregates`` and ``hypervisors``),
as plain dicts with Nova API key names::

    {
        "flavors": [{"id", "name", "vcpus", "ram", "disk", "swap", "OS-FLV-EXT-DATA:ephemeral",
                     "os-flavor-access:is_public", "OS-FLV-DISABLED:disabled", "description",
                     "extra_specs": {...},
                     "access_project_ids": [project id, ...] (private flavours; None if unreadable)}],
        "projects": {project id: name},   # names of the projects above, if Keystone allows
        "instance_counts": {"by_id": {flavor id: n}, "by_name": {flavor name: n}, "total": n}
                           # instances per flavour (None if the servers couldn't be listed)
        "aggregates": [{"id", "name", "availability_zone", "hosts": [...], "metadata": {...}}],
        "hypervisors": [{"id", "hypervisor_hostname", "state", "status", "hypervisor_type",
                         "service": {"host", ...}}],
        "fetched_at": oldest dataset's fetch time (epoch seconds),
        "warnings": ["...", ...],
    }

Flavours are listed public and private (``is_public=None``, admin only),
with the projects that may use each private one (see
:func:`osviz.shared.fetch_flavors`); their names come from Keystone.

Instances are counted per flavour from one ``servers(details=True,
all_projects=True)`` listing. From microversion 2.47 a server embeds its
flavour by ``original_name`` (no ID), so those are counted by name; older
clouds give the flavour's ID.
"""

import logging
import time

from osviz.client import Backend

log = logging.getLogger(__name__)


def _attr(obj, key):
    """A field of an SDK resource or a plain dict."""
    if obj is None:
        return None
    if isinstance(obj, dict) and not hasattr(obj, "_body"):
        return obj.get(key)
    return getattr(obj, key, None)


def flavor_ref(server_flavor):
    """``(name, id)`` of a server's flavour: the embedded ``original_name`` (2.47+, id None), else the ID.

    Don't trust ``id`` when ``original_name`` is set: the SDK copies the name into it.
    """
    name = _attr(server_flavor, "original_name")
    if name:
        return name, None
    flavor_id = _attr(server_flavor, "id")
    return None, (str(flavor_id) if flavor_id else None)


class FlavorBackend(Backend):
    """Read-only view of flavours and aggregates. Needs Nova admin rights for aggregates and hypervisors."""

    def inventory(self, refresh=False):
        """The inventory; ``refresh`` fetches every dataset afresh instead of using the cache."""
        since = time.time() if refresh else 0.0
        result = {"flavors": [], "aggregates": [], "hypervisors": [], "projects": {}, "warnings": []}
        used = []

        def get(name):
            dataset = self.shared.get(name, since)
            used.append(dataset)
            return dataset.value

        with self.timed("flavours", lambda: (
                f"{len(result['flavors'])} flavour(s), {len(result['aggregates'] or [])} aggregate(s), "
                f"{len(result['hypervisors'] or [])} hypervisor(s)")):
            result["flavors"] = [dict(f) for f in get("flavors")]
            result["projects"] = self._project_names(result, get)
            result["instance_counts"] = self._instance_counts(result["warnings"], get)
            try:
                result["aggregates"] = get("aggregates")
                result["hypervisors"] = get("hypervisors")["hypervisors"]
            except Exception as exc:  # noqa: BLE001 - flavours are still worth showing
                log.info("Aggregates or hypervisors unavailable: %s", exc)
                result["warnings"].append(
                    f"Aggregates or hypervisors unavailable, so eligible hypervisors aren't shown: {exc}")
                result["aggregates"] = result["hypervisors"] = None
        for d in used:
            result["warnings"][:0] = [w for w in d.warnings if w not in result["warnings"]]
        result["fetched_at"] = min(d.fetched_at for d in used)
        return result

    @staticmethod
    def _instance_counts(warnings, get):
        """Instances per flavour, ``{by_id, by_name, total}``; None (and a warning) if unavailable."""
        by_id, by_name, total = {}, {}, 0
        try:
            servers = get("servers")
        except Exception as exc:  # noqa: BLE001 - flavours are still worth showing
            log.info("Servers unavailable: %s", exc)
            warnings.append(f"Instances couldn't be listed, so instance counts aren't shown: {exc}")
            return None
        for server in servers:
            total += 1
            name, flavor_id = flavor_ref(server.get("flavor"))
            if name:
                by_name[name] = by_name.get(name, 0) + 1
            elif flavor_id:
                by_id[flavor_id] = by_id.get(flavor_id, 0) + 1
        return {"by_id": by_id, "by_name": by_name, "total": total}

    @staticmethod
    def _project_names(result, get):
        """Names of the projects that may use the private flavours (empty if none, or unreadable)."""
        wanted = {p for f in result["flavors"] for p in f.get("access_project_ids") or ()}
        if not wanted:
            return {}
        try:
            return {pid: name for pid, name in get("projects").items() if pid in wanted}
        except Exception as exc:  # noqa: BLE001 - IDs still identify the projects
            log.info("Keystone projects unavailable: %s", exc)
            result["warnings"].append(f"Project names unavailable, so only their IDs are shown: {exc}")
            return {}
