"""Collect Nova flavours (with extra specs), host aggregates and hypervisors.

The inventory is three API calls, converted to plain dicts with Nova API key
names::

    {
        "flavors": [{"id", "name", "vcpus", "ram", "disk", "swap", "OS-FLV-EXT-DATA:ephemeral",
                     "os-flavor-access:is_public", "OS-FLV-DISABLED:disabled", "description",
                     "extra_specs": {...},
                     "access_project_ids": [project id, ...] (private flavours; None if unreadable)}],
        "projects": {project id: name},   # names of the projects above, if Keystone allows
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
"""

import concurrent.futures
import logging

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

EXTRA_SPECS_MICROVERSION = "2.61"
WORKERS = 8  # concurrent flavour access requests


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
            try:
                result["aggregates"] = [to_plain(a) for a in compute.aggregates()]
                result["hypervisors"] = [to_plain(h) for h in compute.hypervisors(details=True)]
            except Exception as exc:  # noqa: BLE001 - flavours are still worth showing
                log.info("Aggregates or hypervisors unavailable: %s", exc)
                result["warnings"].append(
                    f"Aggregates or hypervisors unavailable, so eligible hypervisors aren't shown: {exc}")
                result["aggregates"] = result["hypervisors"] = None
        return result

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
