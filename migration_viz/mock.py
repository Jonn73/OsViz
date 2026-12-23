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

"""Demo migrations with the same shape as :class:`MigrationBackend` output.

Enabled with ``OSVIZ_MOCK=1``. Timestamps are relative to now, so running
ones keep ticking. It covers every state the page shows: running live and
cold migrations, queued ones (one with no destination yet), failures,
a resize awaiting confirmation, completed ones and a deleted instance.
``history()`` gives the instance tool's demo ``web-01`` (whose resize is in
the recent list) several older migrations as well; other instances get
their recent ones.
"""

import datetime
import time

from instance_viz.mock import _WEB01
from osviz import mock_delay

from .backend import WINDOW_HOURS, iso, utcnow


def _migration(n, status, mtype, source, dest, started_ago, updated_ago, name, instance=None):
    now = utcnow()

    def ts(ago):
        return (now - datetime.timedelta(seconds=ago)).strftime("%Y-%m-%dT%H:%M:%S.000000")

    return {
        "id": n, "uuid": f"6d6d6d6d-0000-4000-8000-{n:012d}",
        "instance_uuid": instance or f"5e5e5e5e-{n:04d}-4000-8000-000000000001",
        "instance_name": name,
        "status": status, "migration_type": mtype,
        "source_compute": source, "source_node": f"{source}.example.com",
        "dest_compute": dest, "dest_node": f"{dest}.example.com" if dest else None,
        "dest_host": None, "created_at": ts(started_ago), "updated_at": ts(updated_ago),
        "old_instance_type_id": 4, "new_instance_type_id": 5 if mtype == "resize" else 4,
        "project_id": "9c1f0e4b6a2d4f0e8b1a3c5d7e9f1a2b", "user_id": "4b4b4b4b4b4b4b4b4b4b4b4b4b4b4b4b",
    }


_MIGRATIONS = (
    (1, "running", "live-migration", "compute-03", "compute-07", 312, 5, "db-primary-01"),
    (2, "running", "live-migration", "compute-03", "compute-08", 1385, 9, "analytics-worker-12"),
    (3, "migrating", "migration", "gpu-02", "gpu-01", 95, 20, "gpu-train-04"),
    (4, "queued", "live-migration", "compute-03", "compute-02", 40, 40, "web-03"),
    (5, "accepted", "evacuation", "compute-05", None, 15, 15, "build-runner-7"),
    (6, "error", "live-migration", "compute-03", "compute-01", 5400, 5340, "cache-02"),
    (7, "failed", "evacuation", "compute-05", "compute-07", 7200, 7130, "app-old-01"),
    (8, "finished", "resize", "compute-02", "compute-08", 3600, 3480, "web-01", _WEB01),
    (9, "completed", "live-migration", "compute-03", "compute-07", 10800, 10620, "web-02"),
    (10, "completed", "live-migration", "compute-03", "compute-08", 14400, 14290, None),
    (11, "confirmed", "migration", "compute-01", "compute-02", 43200, 42900, "batch-17"),
    (12, "cancelled", "live-migration", "compute-08", "compute-01", 60000, 59950, "jupyter-5"),
)

DAY = 86400
# Older migrations of web-01, beyond the 24-hour window.
_WEB01_HISTORY = (
    (101, "completed", "live-migration", "compute-01", "compute-02", 3 * DAY, 3 * DAY - 140, "web-01", _WEB01),
    (102, "error", "live-migration", "compute-04", "compute-01", 20 * DAY, 20 * DAY - 600, "web-01", _WEB01),
    (103, "completed", "live-migration", "compute-04", "compute-01", 20 * DAY - 3600, 20 * DAY - 3700,
     "web-01", _WEB01),
    (104, "confirmed", "resize", "compute-03", "compute-04", 95 * DAY, 95 * DAY - 400, "web-01", _WEB01),
    (105, "completed", "evacuation", "compute-06", "compute-03", 180 * DAY, 180 * DAY - 300, "web-01", _WEB01),
)


class MockBackend:
    def reset(self):
        pass

    def recent(self, hours=WINDOW_HOURS):
        time.sleep(mock_delay())
        now = utcnow()
        return {"migrations": [_migration(*m) for m in _MIGRATIONS], "now": iso(now),
                "since": iso(now - datetime.timedelta(hours=hours)), "hours": hours, "warnings": []}

    def history(self, instance_id):
        time.sleep(mock_delay())
        found = [_migration(*m) for m in _MIGRATIONS + _WEB01_HISTORY]
        return {"migrations": [m for m in found if m["instance_uuid"] == instance_id], "now": iso(utcnow()),
                "since": None, "hours": None, "instance_id": instance_id, "warnings": []}
