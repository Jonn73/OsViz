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

"""Every Placement resource provider's inventory and usage, plus Nova's hypervisors, from the shared cache.

The inventory comes from the datasets every tool shares (:mod:`osviz.shared`:
``placement`` and ``hypervisors``), as plain dicts with Placement and Nova API
key names::

    {
        "providers": [{"uuid", "name", "parent_provider_uuid", "root_provider_uuid", "generation",
                       "inventories": {"VCPU": {"total", "reserved", "min_unit", "max_unit",
                                                "step_size", "allocation_ratio"}, ...},
                       "usages": {"VCPU": 12, ...},
                       "error": None or "why the inventory or usage couldn't be read"}],
        "hypervisors": [{"id", "hypervisor_hostname", "state", "status", "hypervisor_type",
                         "host_ip", "service": {"host", ...}}],
        "fetched_at": oldest dataset's fetch time (epoch seconds),
        "warnings": ["...", ...],
    }

Placement has no call returning every provider's inventory, so each provider
costs two requests (inventories and usages), made ``WORKERS`` at a time.
Nova names each compute node's resource provider after the hypervisor and
gives it the hypervisor's UUID; nested providers (vGPUs, PCI devices,
bandwidth) hang below it through ``root_provider_uuid``.

:meth:`ResourceBackend.instances` lists the instances on one compute host,
like ``openstack server list --all-projects --host <host>``, from the shared
``servers`` dataset (filtered on ``OS-EXT-SRV-ATTR:host``)::

    {"host": "compute-1", "servers": [server dicts (Nova API names)],
     "images": {image id: name or None}, "fetched_at": ..., "warnings": ["...", ...]}
"""

import concurrent.futures
import logging
import time

from osviz.client import Backend
from osviz.shared import WORKERS

log = logging.getLogger(__name__)


class ResourceBackend(Backend):
    """Read-only view of Placement inventories. Needs Placement (and, for hypervisor state, Nova) admin."""

    def inventory(self, refresh=False):
        """The inventory; ``refresh`` fetches every dataset afresh instead of using the cache."""
        since = time.time() if refresh else 0.0
        result = {"providers": [], "hypervisors": [], "warnings": []}
        with self.timed("resource inventory", lambda: (
                f"{len(result['providers'])} provider(s), {len(result['hypervisors'])} hypervisor(s)")):
            placement = self.shared.get("placement", since)
            used = [placement]
            result["providers"] = placement.value
            try:
                hypervisors = self.shared.get("hypervisors", since)
                used.append(hypervisors)
                result["hypervisors"] = hypervisors.value["hypervisors"]
            except Exception as exc:  # noqa: BLE001 - hypervisors only add state and status
                log.info("Hypervisors unavailable: %s", exc)
                result["warnings"].append(f"Nova hypervisors unavailable, so state and status aren't shown: {exc}")
        for d in used:
            result["warnings"][:0] = [w for w in d.warnings if w not in result["warnings"]]
        result["fetched_at"] = min(d.fetched_at for d in used)
        return result

    def _image_name(self, image_id):
        try:
            return self.conn.image.get_image(image_id).name, None
        except Exception as exc:  # noqa: BLE001 - a deleted or hidden image only loses its name
            log.info("Image %s unavailable: %s", image_id, exc)
            return None, exc

    def instances(self, host, refresh=False):
        """The instances on compute host ``host`` (all projects), with their images' names."""
        result = {"host": host, "servers": [], "images": {}, "warnings": []}
        with self.timed(f"instances on {host}", lambda: f"{len(result['servers'])} instance(s)"):
            servers = self.shared.get("servers", time.time() if refresh else 0.0)
            result["fetched_at"] = servers.fetched_at
            result["warnings"].extend(servers.warnings)
            result["servers"] = [s for s in servers.value if s.get("OS-EXT-SRV-ATTR:host") == host]
            ids = sorted({image_id(s) for s in result["servers"]} - {None})
            with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
                looked_up = dict(zip(ids, pool.map(self._image_name, ids)))
            result["images"] = {i: name for i, (name, _) in looked_up.items()}
            failed = [exc for _, exc in looked_up.values() if exc]
            if failed:
                result["warnings"].append(f"Could not read the name of {len(failed)} image(s), so their IDs are "
                                          f"shown: {failed[0]}")
        return result


def image_id(server):
    """The server's image ID, or None when it was booted from a volume."""
    image = server.get("image")
    return (image.get("id") or None) if isinstance(image, dict) else None
