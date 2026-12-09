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

"""Turn recent migrations into table rows, grouped by state."""

import datetime

from .backend import parse_time

# Nova migration statuses by the state the page shows. Cold migrations and
# resizes stop at "finished" until the resize is confirmed or reverted.
RUNNING = {"pre-migrating", "preparing", "migrating", "running", "post-migrating", "confirming", "reverting",
           "cancelling"}
QUEUED = {"queued", "accepted"}
FAILED = {"error", "failed"}
WAITING = {"finished"}
DONE = {"completed", "confirmed", "reverted", "done", "cancelled"}
# Display order and labels.
STATES = (("running", "Running"), ("queued", "Queued"), ("failed", "Failed"),
          ("waiting", "Awaiting confirmation"), ("done", "Completed"), ("other", "Other"))
TYPES = {"live-migration": "Live", "migration": "Cold", "resize": "Resize", "evacuation": "Evacuation"}
# The source-host log search linked from each row covers the migration plus this margin either side.
LOG_MARGIN = datetime.timedelta(minutes=15)


def state(status):
    status = (status or "").lower()
    for name, members in (("running", RUNNING), ("queued", QUEUED), ("failed", FAILED),
                          ("waiting", WAITING), ("done", DONE)):
        if status in members:
            return name
    return "other"


def duration(seconds):
    """``1h 02m 05s``, ``4m 10s`` or ``12s``."""
    if seconds is None:
        return ""
    seconds = max(int(seconds), 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s" if m else f"{s}s"


def stamp(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else ""


def log_window(created, updated, ticking):
    """``(from, to)`` for the log search (UTC ``datetime-local`` values); ``to`` is empty (now) while it runs."""
    if not created:
        return "", ""
    fmt = "%Y-%m-%dT%H:%M:%S"
    end = "" if ticking or not updated else (updated + LOG_MARGIN).strftime(fmt)
    return (created - LOG_MARGIN).strftime(fmt), end


def build(data):
    now = parse_time(data["now"])
    order = {name: i for i, (name, _) in enumerate(STATES)}
    rows = []
    for m in data["migrations"]:
        st = state(m.get("status"))
        created, updated = parse_time(m.get("created_at")), parse_time(m.get("updated_at"))
        if st in ("running", "queued"):
            # Still going: how long since it started (or was queued), ticking on the page.
            elapsed = (now - created).total_seconds() if created else None
            ticking = True
        else:
            elapsed = (updated - created).total_seconds() if created and updated else None
            ticking = False
        logs_from, logs_to = log_window(created, updated, ticking)
        rows.append({
            "id": m.get("uuid") or m.get("id"),
            "state": st,
            "status": m.get("status") or "unknown",
            "type": TYPES.get(m.get("migration_type"), m.get("migration_type") or ""),
            "instance_id": m.get("instance_uuid"),
            "instance_name": m.get("instance_name"),
            "source": m.get("source_compute") or "",
            "source_node": m.get("source_node") or "",
            "dest": m.get("dest_compute") or "",
            "dest_node": m.get("dest_node") or "",
            "created": stamp(created),
            "created_iso": created.isoformat() if created else "",
            "updated": stamp(updated),
            "elapsed": duration(elapsed),
            "ticking": ticking and created is not None,
            "logs_from": logs_from,
            "logs_to": logs_to,
            "_sort": (order[st], -(created.timestamp() if created else 0)),
        })
    if data.get("instance_id"):
        # One instance's history: newest first, whatever the state.
        rows.sort(key=lambda r: r["_sort"][1])
    else:
        # Running ones longest-running first; every other group newest first.
        rows.sort(key=lambda r: (r["_sort"][0], -r["_sort"][1] if r["state"] == "running" else r["_sort"][1]))
    counts = {name: 0 for name, _ in STATES}
    for r in rows:
        counts[r["state"]] += 1
    return {
        "rows": rows,
        "counts": [{"state": name, "label": label, "count": counts[name]} for name, label in STATES
                   if counts[name] or name in ("running", "queued", "failed")],
        "now": stamp(now),
        "now_iso": now.isoformat(),
        "hours": data["hours"],
        "instance_id": data.get("instance_id"),
        "instance_name": next((r["instance_name"] for r in rows if r["instance_name"]), None),
        "warnings": data.get("warnings") or [],
    }
