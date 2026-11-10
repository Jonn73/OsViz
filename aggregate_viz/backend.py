"""Collect Nova host aggregates, hypervisors and compute services.

The inventory is three API calls, converted to plain dicts with Nova API key
names::

    {
        "aggregates": [{"id", "name", "availability_zone", "hosts": [...], "metadata": {...}}],
        "hypervisors": [{"id", "hypervisor_hostname", "state", "status", "service": {"host", ...},
                         "vcpus", "vcpus_used", "memory_mb", ..., "servers": [{"name", "uuid"}]}],
        "services": [{"host", "zone", "state", "status", "disabled_reason", ...}],
        "microversion": "2.87",
        "kernels": {hypervisor id: {"address", "sys_descr", "kernel", "error"}} or None,
        "warnings": ["...", ...],
    }

``kernels`` comes from SNMP (:class:`osviz.snmp.KernelProbe`, ``sysDescr.0``
of each hypervisor), and is None when no SNMP community is configured.
"""

import logging

from osviz.client import Backend, to_plain
from osviz.snmp import KernelProbe

log = logging.getLogger(__name__)

# Nova removed vcpus/memory/disk/running_vms from the hypervisor API in 2.88,
# and with_servers needs 2.53. Ask for at most 2.87 to keep the usage figures.
HYPERVISOR_MICROVERSION = "2.87"
WITH_SERVERS_MICROVERSION = (2, 53)


def _version_tuple(value):
    major, _, minor = str(value).partition(".")
    return int(major), int(minor or 0)


class AggregateBackend(Backend):
    """Read-only view of the cloud's host aggregates. Needs Nova admin rights."""

    def __init__(self, client, probe=None):
        super().__init__(client)
        self.probe = probe if probe is not None else KernelProbe()

    def hypervisor_microversion(self):
        """The highest microversion up to 2.87 that the cloud supports, or None."""
        from openstack import utils

        return utils.maximum_supported_microversion(self.conn.compute, HYPERVISOR_MICROVERSION)

    def inventory(self):
        compute = self.conn.compute
        warnings = []
        result = {}
        with self.timed("aggregates", lambda: (
                f"{len(result.get('aggregates', []))} aggregate(s), "
                f"{len(result.get('hypervisors', []))} hypervisor(s)")):
            result["aggregates"] = [to_plain(a) for a in compute.aggregates()]

            microversion = self.hypervisor_microversion()
            query = {"details": True}
            if microversion:
                query["microversion"] = microversion
                if _version_tuple(microversion) >= WITH_SERVERS_MICROVERSION:
                    query["with_servers"] = True
            result["hypervisors"] = [to_plain(h) for h in compute.hypervisors(**query)]
            result["microversion"] = microversion

            try:
                result["services"] = [to_plain(s) for s in compute.services(binary="nova-compute")]
            except Exception as exc:  # noqa: BLE001 - services only add zones and reasons
                log.info("Compute services unavailable: %s", exc)
                warnings.append(f"Compute services unavailable: {exc}")
                result["services"] = []
        kernels = self.probe.lookup(result["hypervisors"])
        result["kernels"] = kernels["results"] if kernels else None
        warnings.extend((kernels or {}).get("warnings") or [])
        result["warnings"] = warnings
        return result
