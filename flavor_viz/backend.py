"""Collect Nova flavours (with extra specs), host aggregates and hypervisors.

The inventory is three API calls, converted to plain dicts with Nova API key
names::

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
        "warnings": ["...", ...],
    }

Flavours are listed public and private (``is_public=None``, admin only).
Extra specs come with the list from microversion 2.61; older clouds cost one
call per flavour with extra specs. Each private flavour costs one call for
the projects that may use it (``os-flavor-access``, ``WORKERS`` at a time),
plus one Keystone call for their names.

Instances are counted per flavour from one ``servers(details=True,
all_projects=True)`` listing. From microversion 2.47 a server embeds its
flavour by ``original_name`` (no ID), so those are counted by name; older
clouds give the flavour's ID.
"""

import concurrent.futures
import logging

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

EXTRA_SPECS_MICROVERSION = "2.61"
WORKERS = 8  # concurrent flavour access requests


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

    def inventory(self):
        from openstack import utils

        compute = self.conn.compute
        result = {"flavors": [], "aggregates": [], "hypervisors": [], "projects": {}, "warnings": []}
        with self.timed("flavours", lambda: (
                f"{len(result['flavors'])} flavour(s), {len(result['aggregates'])} aggregate(s), "
                f"{len(result['hypervisors'])} hypervisor(s)")):
            # At 2.61+ the list carries extra_specs, so only fetch them separately on older clouds
            # (otherwise every flavour without extra specs would cost a call).
            listed = utils.supports_microversion(compute, EXTRA_SPECS_MICROVERSION)
            # "None" lists public and private flavours (admin only; others get the public ones).
            result["flavors"] = [to_plain(f) for f in compute.flavors(details=True, is_public="None",
                                                                      get_extra_specs=not listed)]
            self._access(result)
            result["instance_counts"] = self._instance_counts(result["warnings"])
            try:
                result["aggregates"] = [to_plain(a) for a in compute.aggregates()]
                result["hypervisors"] = [to_plain(h) for h in compute.hypervisors(details=True)]
            except Exception as exc:  # noqa: BLE001 - flavours are still worth showing
                log.info("Aggregates or hypervisors unavailable: %s", exc)
                result["warnings"].append(
                    f"Aggregates or hypervisors unavailable, so eligible hypervisors aren't shown: {exc}")
                result["aggregates"] = result["hypervisors"] = None
        return result

    def _instance_counts(self, warnings):
        """Instances per flavour, ``{by_id, by_name, total}``; None (and a warning) if unavailable."""
        by_id, by_name, total = {}, {}, 0
        try:
            for server in self.conn.compute.servers(details=True, all_projects=True):
                total += 1
                name, flavor_id = flavor_ref(_attr(server, "flavor"))
                if name:
                    by_name[name] = by_name.get(name, 0) + 1
                elif flavor_id:
                    by_id[flavor_id] = by_id.get(flavor_id, 0) + 1
        except Exception as exc:  # noqa: BLE001 - flavours are still worth showing
            log.info("Servers unavailable: %s", exc)
            warnings.append(f"Instances couldn't be listed, so instance counts aren't shown: {exc}")
            return None
        return {"by_id": by_id, "by_name": by_name, "total": total}

    def _flavor_access(self, flavor_id):
        try:
            return [a.get("tenant_id") for a in self.conn.compute.get_flavor_access(flavor_id)], None
        except Exception as exc:  # noqa: BLE001 - one flavour's access list shouldn't hide the rest
            log.info("Access list of flavour %s unavailable: %s", flavor_id, exc)
            return None, exc

    def _access(self, result):
        """Set ``access_project_ids`` on each private flavour, and ``projects`` to their names."""
        private = [f for f in result["flavors"] if f.get("os-flavor-access:is_public") is False]
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            answers = list(pool.map(self._flavor_access, [f["id"] for f in private]))
        failed = []
        for flavor, (ids, exc) in zip(private, answers):
            flavor["access_project_ids"] = ids
            if exc is not None:
                failed.append((flavor.get("name"), exc))
        if failed:
            result["warnings"].append(
                f"Could not read which projects may use {len(failed)} private flavour(s) "
                f"({', '.join(sorted(n or '?' for n, _ in failed)[:10])}): {failed[0][1]}")
        wanted = {p for ids, _ in answers for p in ids or ()}
        if not wanted:
            return
        try:
            result["projects"] = {p.id: p.name for p in self.conn.identity.projects() if p.id in wanted}
        except Exception as exc:  # noqa: BLE001 - IDs still identify the projects
            log.info("Keystone projects unavailable: %s", exc)
            result["warnings"].append(f"Project names unavailable, so only their IDs are shown: {exc}")
