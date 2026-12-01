"""What the network command builder reads from OpenStack (it never changes anything).

``projects(refresh)`` is the shared Keystone ``projects`` dataset (id → name)
with its ``fetched_at`` and warnings. ``existing()`` lists the networks (with
their provider attributes, admin only) and subnets, to warn about a VLAN,
name or prefix already in use; it is kept for :data:`EXISTING_TTL` seconds
per worker, since the page asks again as the form changes.
"""

import logging
import threading
import time

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

EXISTING_TTL = 60
NETWORK_FIELDS = ("id", "name", "provider:network_type", "provider:physical_network", "provider:segmentation_id",
                  "segments")
SUBNET_FIELDS = ("id", "name", "cidr", "network_id")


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
        """``{networks: [...], subnets: [...]}`` (API names, a few fields each); raises on failure."""
        with self._lock:
            if not refresh and self._existing and self._clock() - self._existing[0] < EXISTING_TTL:
                return self._existing[1]
        conn = self.conn
        networks = [{k: v for k, v in to_plain(n).items() if k in NETWORK_FIELDS} for n in conn.network.networks()]
        subnets = [{k: v for k, v in to_plain(s).items() if k in SUBNET_FIELDS} for s in conn.network.subnets()]
        value = {"networks": networks, "subnets": subnets}
        with self._lock:
            self._existing = (self._clock(), value)
        return value
