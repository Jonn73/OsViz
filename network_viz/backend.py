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

"""What the network command builder reads from OpenStack (it never changes anything).

``projects(refresh)`` is the shared Keystone ``projects`` dataset (id → name)
with its ``fetched_at`` and warnings. ``existing()`` lists the networks (with
their provider attributes, admin only), subnets and ``access_as_shared`` RBAC
policies: a VLAN already in use means the commands modify that network, and a
name or prefix in use is warned about. It is kept for :data:`EXISTING_TTL`
seconds per worker, since the page asks again as the form changes.
"""

import logging
import threading
import time

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

EXISTING_TTL = 60
NETWORK_FIELDS = ("id", "name", "provider:network_type", "provider:physical_network", "provider:segmentation_id",
                  "segments", "port_security_enabled", "shared")
SUBNET_FIELDS = ("id", "name", "cidr", "network_id", "gateway_ip", "enable_dhcp", "dns_nameservers",
                 "allocation_pools", "ip_version", "ipv6_address_mode")
RBAC_FIELDS = ("id", "object_id", "target_tenant", "target_project_id")


class NetworkBackend(Backend):
    def __init__(self, client, clock=time.monotonic):
        super().__init__(client)
        self._clock = clock
        self._lock = threading.Lock()
        self._existing = None  # (time, value)

    def projects(self, refresh=False):
        """``{projects: {id: name}, fetched_at, warnings}``; raises when Keystone can't be read."""
        since = time.time() if refresh else 0.0
        d = self.shared.get("projects", since)
        return {"projects": d.value, "fetched_at": d.fetched_at, "warnings": list(d.warnings)}

    def existing(self, refresh=False):
        """``{networks, subnets, rbac}`` (API names, a few fields each); raises on failure."""
        with self._lock:
            if not refresh and self._existing and self._clock() - self._existing[0] < EXISTING_TTL:
                return self._existing[1]
        conn = self.conn
        networks = [{k: v for k, v in to_plain(n).items() if k in NETWORK_FIELDS} for n in conn.network.networks()]
        subnets = [{k: v for k, v in to_plain(s).items() if k in SUBNET_FIELDS} for s in conn.network.subnets()]
        rbac = [{k: v for k, v in to_plain(r).items() if k in RBAC_FIELDS}
                for r in conn.network.rbac_policies(object_type="network", action="access_as_shared")]
        value = {"networks": networks, "subnets": subnets, "rbac": rbac}
        with self._lock:
            self._existing = (self._clock(), value)
        return value
