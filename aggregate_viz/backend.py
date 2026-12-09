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

"""Nova host aggregates, hypervisors and compute services, from the shared cache.

The inventory comes from the datasets every tool shares (:mod:`osviz.shared`:
``aggregates``, ``hypervisors`` and ``services``, each one Nova call when not
cached), as plain dicts with Nova API key names::

    {
        "aggregates": [{"id", "name", "availability_zone", "hosts": [...], "metadata": {...}}],
        "hypervisors": [{"id", "hypervisor_hostname", "state", "status", "service": {"host", ...},
                         "vcpus", "vcpus_used", "memory_mb", ..., "servers": [{"name", "uuid"}]}],
        "services": [{"host", "zone", "state", "status", "disabled_reason", ...}],
        "microversion": "2.87",
        "kernels": {hypervisor id: {"address", "sys_descr", "kernel", "error"}} or None,
        "fetched_at": oldest dataset's fetch time (epoch seconds),
        "warnings": ["...", ...],
    }

``kernels`` comes from SNMP (:class:`osviz.snmp.KernelProbe`, ``sysDescr.0``
of each hypervisor), and is None when no SNMP community is configured.
"""

import logging
import time

from osviz.client import Backend
from osviz.snmp import KernelProbe

log = logging.getLogger(__name__)


class AggregateBackend(Backend):
    """Read-only view of the cloud's host aggregates. Needs Nova admin rights."""

    def __init__(self, client, probe=None):
        super().__init__(client)
        self.probe = probe if probe is not None else KernelProbe.shared()

    def inventory(self, refresh=False):
        """The inventory; ``refresh`` fetches every dataset afresh instead of using the cache."""
        since = time.time() if refresh else 0.0
        warnings = []
        result = {}
        with self.timed("aggregates", lambda: (
                f"{len(result.get('aggregates', []))} aggregate(s), "
                f"{len(result.get('hypervisors', []))} hypervisor(s)")):
            aggregates = self.shared.get("aggregates", since)
            hypervisors = self.shared.get("hypervisors", since)
            used = [aggregates, hypervisors]
            result["aggregates"] = aggregates.value
            result["hypervisors"] = hypervisors.value["hypervisors"]
            result["microversion"] = hypervisors.value["microversion"]
            try:
                services = self.shared.get("services", since)
                used.append(services)
                result["services"] = services.value
            except Exception as exc:  # noqa: BLE001 - services only add zones and reasons
                log.info("Compute services unavailable: %s", exc)
                warnings.append(f"Compute services unavailable: {exc}")
                result["services"] = []
        for d in used:
            warnings.extend(w for w in d.warnings if w not in warnings)
        result["fetched_at"] = min(d.fetched_at for d in used)
        kernels = self.probe.lookup(result["hypervisors"])
        result["kernels"] = kernels["results"] if kernels else None
        warnings.extend((kernels or {}).get("warnings") or [])
        result["warnings"] = warnings
        return result
