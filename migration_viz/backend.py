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

"""Collect recent Nova instance migrations through the OpenStack SDK.

``recent()`` returns every migration updated in the last ``hours`` hours::

    {
        "migrations": [{...Nova migration, API key names..., "instance_name": str | None}],
        "now": "<ISO 8601 UTC>", "since": "<ISO 8601 UTC>", "hours": 24,
        "warnings": ["...", ...],
    }

``history(instance_id)`` returns the same shape with every migration Nova
still has for one instance (``hours`` is None, ``instance_id`` is set).

``os-migrations`` is filtered with ``changes-since`` (microversion 2.59+, on
``updated_at``) and again here, for clouds that ignore it. Migrations only
carry the instance UUID, so names are looked up and cached for
:data:`NAME_TTL` seconds: one ``GET /servers/<id>`` per new instance, or a
single server listing when there are many (a deleted instance has no name).
"""

import datetime
import logging
import threading
import time

from osviz.client import Backend, to_plain

log = logging.getLogger(__name__)

WINDOW_HOURS = 24
NAME_TTL = 3600       # seconds an instance name is reused
BULK_NAMES = 25       # more unknown instances than this: list all servers once instead


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def parse_time(value):
    """A Nova timestamp (``2026-10-27T10:15:30.000000``, UTC, often without an offset) as an aware datetime."""
    if not value:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_not_found(exc):
    return type(exc).__name__ in ("NotFoundException", "ResourceNotFound")


class MigrationBackend(Backend):
    """Queries Nova over the shared connection."""

    def __init__(self, client):
        super().__init__(client)
        self._names = {}  # instance UUID -> (name or None, monotonic time looked up)
        self._names_lock = threading.Lock()

    def recent(self, hours=WINDOW_HOURS):
        now = utcnow()
        since = now - datetime.timedelta(hours=hours)
        warnings, migrations = [], []
        with self.timed(f"migrations since {iso(since)}", lambda: f"{len(migrations)} migration(s)"):
            for m in self.conn.compute.migrations(changes_since=iso(since)):
                m = to_plain(m)
                changed = parse_time(m.get("updated_at")) or parse_time(m.get("created_at"))
                if changed is None or changed >= since:
                    migrations.append(m)
            names = self.instance_names({m.get("instance_uuid") for m in migrations} - {None}, warnings)
        for m in migrations:
            m["instance_name"] = names.get(m.get("instance_uuid"))
        return {"migrations": migrations, "now": iso(now), "since": iso(since), "hours": hours,
                "warnings": warnings}

    def history(self, instance_id):
        """Every migration of one instance, newest first (``os-migrations?instance_uuid=``)."""
        now = utcnow()
        warnings, migrations = [], []
        with self.timed(f"migrations of {instance_id}", lambda: f"{len(migrations)} migration(s)"):
            # The SDK sends server_id as instance_uuid; filter again for clouds that ignore it.
            migrations = [m for m in (to_plain(m) for m in self.conn.compute.migrations(server_id=instance_id))
                          if m.get("instance_uuid") == instance_id]
            names = self.instance_names({instance_id}, warnings) if migrations else {}
        for m in migrations:
            m["instance_name"] = names.get(instance_id)
        return {"migrations": migrations, "now": iso(now), "since": None, "hours": None,
                "instance_id": instance_id, "warnings": warnings}

    def instance_names(self, uuids, warnings):
        """``{uuid: name or None}``; failures other than "not found" add a warning and aren't cached."""
        compute = self.conn.compute
        with self._names_lock:
            fresh = time.monotonic() - NAME_TTL
            unknown = [u for u in uuids if u not in self._names or self._names[u][1] < fresh]
            if len(unknown) > BULK_NAMES:
                try:
                    listed = {s.id: s.name for s in compute.servers(details=False, all_projects=True)}
                    for u in unknown:
                        self._names[u] = (listed.get(u), time.monotonic())
                    unknown = []
                except Exception as exc:  # noqa: BLE001 - fall back to one lookup per instance
                    log.warning("Listing servers for instance names failed: %s", exc)
            failed = None
            for u in unknown:
                try:
                    self._names[u] = (compute.get_server(u).name, time.monotonic())
                except Exception as exc:  # noqa: BLE001
                    if not _is_not_found(exc):
                        failed = exc  # e.g. a policy refusal: the rest would fail the same way
                        break
                    self._names[u] = (None, time.monotonic())  # deleted since
            if failed:
                warnings.append(f"Some instance names are missing: {failed}")
            return {u: self._names[u][0] for u in uuids if u in self._names}
