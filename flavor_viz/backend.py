"""Collect Nova flavours (with extra specs), host aggregates and hypervisors.

The inventory is three API calls, converted to plain dicts with Nova API key
names::

    {
        "flavors": [{"id", "name", "vcpus", "ram", "disk", "swap", "OS-FLV-EXT-DATA:ephemeral",
                     "os-flavor-access:is_public", "OS-FLV-DISABLED:disabled", "description",
                     "extra_specs": {...}}],
        "aggregates": [{"id", "name", "availability_zone", "hosts": [...], "metadata": {...}}],
        "hypervisors": [{"id", "hypervisor_hostname", "state", "status", "hypervisor_type",
                         "service": {"host", ...}}],
        "warnings": ["...", ...],
    }

Flavours are listed public and private (``is_public=None``, admin only).
Extra specs come with the list from microversion 2.61; older clouds cost one
call per flavour with extra specs.
"""

import logging

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

EXTRA_SPECS_MICROVERSION = "2.61"


class FlavorBackend(Backend):
    """Read-only view of flavours and aggregates. Needs Nova admin rights for aggregates and hypervisors."""

    def inventory(self):
        from openstack import utils

        compute = self.conn.compute
        result = {"flavors": [], "aggregates": [], "hypervisors": [], "warnings": []}
        with self.timed("flavours", lambda: (
                f"{len(result['flavors'])} flavour(s), {len(result['aggregates'])} aggregate(s), "
                f"{len(result['hypervisors'])} hypervisor(s)")):
            # At 2.61+ the list carries extra_specs, so only fetch them separately on older clouds
            # (otherwise every flavour without extra specs would cost a call).
            listed = utils.supports_microversion(compute, EXTRA_SPECS_MICROVERSION)
            # "None" lists public and private flavours (admin only; others get the public ones).
            result["flavors"] = [to_plain(f) for f in compute.flavors(details=True, is_public="None",
                                                                      get_extra_specs=not listed)]
            try:
                result["aggregates"] = [to_plain(a) for a in compute.aggregates()]
                result["hypervisors"] = [to_plain(h) for h in compute.hypervisors(details=True)]
            except Exception as exc:  # noqa: BLE001 - flavours are still worth showing
                log.info("Aggregates or hypervisors unavailable: %s", exc)
                result["warnings"].append(
                    f"Aggregates or hypervisors unavailable, so eligible hypervisors aren't shown: {exc}")
                result["aggregates"] = result["hypervisors"] = None
        return result
