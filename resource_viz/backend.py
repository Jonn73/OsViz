"""Collect every Placement resource provider's inventory and usage, plus Nova's hypervisors.

The inventory is plain dicts with Placement and Nova API key names::

    {
        "providers": [{"uuid", "name", "parent_provider_uuid", "root_provider_uuid", "generation",
                       "inventories": {"VCPU": {"total", "reserved", "min_unit", "max_unit",
                                                "step_size", "allocation_ratio"}, ...},
                       "usages": {"VCPU": 12, ...},
                       "error": None or "why the inventory or usage couldn't be read"}],
        "hypervisors": [{"id", "hypervisor_hostname", "state", "status", "hypervisor_type",
                         "host_ip", "service": {"host", ...}}],
        "warnings": ["...", ...],
    }

Placement has no call returning every provider's inventory, so each provider
costs two requests (inventories and usages), made ``WORKERS`` at a time.
Nova names each compute node's resource provider after the hypervisor and
gives it the hypervisor's UUID; nested providers (vGPUs, PCI devices,
bandwidth) hang below it through ``root_provider_uuid``.
"""

import concurrent.futures
import logging

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

# 1.14 adds parent_provider_uuid and root_provider_uuid (nested providers).
PLACEMENT_MICROVERSION = "1.14"
WORKERS = 8  # concurrent Placement requests while reading inventories and usages


class ResourceBackend(Backend):
    """Read-only view of Placement inventories. Needs Placement (and, for hypervisor state, Nova) admin."""

    def _get(self, path):
        """GET a Placement path and return the JSON body, raising the SDK's exception on an error status."""
        from openstack import exceptions

        response = self.conn.placement.get(path, microversion=PLACEMENT_MICROVERSION)
        exceptions.raise_from_response(response)
        return response.json()

    def _provider(self, rp):
        uuid = rp["uuid"]
        out = {key: rp.get(key) for key in ("uuid", "name", "parent_provider_uuid", "root_provider_uuid",
                                            "generation")}
        out.update(inventories={}, usages={}, error=None)
        try:
            out["inventories"] = self._get(f"/resource_providers/{uuid}/inventories").get("inventories") or {}
            out["usages"] = self._get(f"/resource_providers/{uuid}/usages").get("usages") or {}
        except Exception as exc:  # noqa: BLE001 - one unreadable provider shouldn't hide the rest
            log.info("Placement provider %s (%s) unreadable: %s", rp.get("name"), uuid, exc)
            out["error"] = str(exc)
        return out

    def inventory(self):
        result = {"providers": [], "hypervisors": [], "warnings": []}
        with self.timed("resource inventory", lambda: (
                f"{len(result['providers'])} provider(s), {len(result['hypervisors'])} hypervisor(s)")):
            listed = self._get("/resource_providers").get("resource_providers") or []
            with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
                result["providers"] = list(pool.map(self._provider, listed))
            unreadable = [p["name"] for p in result["providers"] if p["error"]]
            if unreadable:
                result["warnings"].append(
                    f"Could not read the inventory or usage of {len(unreadable)} resource provider(s): "
                    + ", ".join(sorted(unreadable)[:10]) + ("…" if len(unreadable) > 10 else ""))
            try:
                result["hypervisors"] = [to_plain(h) for h in self.conn.compute.hypervisors(details=True)]
            except Exception as exc:  # noqa: BLE001 - hypervisors only add state and status
                log.info("Hypervisors unavailable: %s", exc)
                result["warnings"].append(f"Nova hypervisors unavailable, so state and status aren't shown: {exc}")
        return result
