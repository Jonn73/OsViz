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

"""Instance migration status tool, mounted at ``/migrations/``.

Lists the Nova migrations (live, cold, resize and evacuation) of the last 24
hours with each instance, its source and destination hypervisor and the
status: running in green, queued in yellow and failed in red, with how long
running ones have been going. The page refreshes the table every
:data:`REFRESH_SECONDS` seconds. ``/migrations/instance/<id>`` shows one
instance's whole migration history (linked from the instance tool). Uses the suite's shared OpenStack
connection (see :mod:`osviz` for configuration).
"""

import logging
import re

from flask import Blueprint, abort, jsonify, render_template, url_for

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)

REFRESH_SECONDS = 30
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def load(backend, instance_id=None):
    """Return ``(data, error)``; failures reset the connection for the next try.

    Without ``instance_id``, the last 24 hours of every instance; with it, that
    instance's whole history.
    """
    try:
        return (backend.history(instance_id) if instance_id else backend.recent()), None
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
        log.exception("Listing migrations failed")
        backend.reset()
        return None, f"OpenStack query failed: {exc}"


def blueprint(backend):
    bp = Blueprint("migrations", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    def render(template, instance_id=None):
        data, error = load(backend, instance_id)
        view = viewmodel.build(data) if data else None
        table_url = (url_for("migrations.instance_table", instance_id=instance_id) if instance_id
                     else url_for("migrations.table"))
        return render_template(template, view=view, error=error, refresh=REFRESH_SECONDS,
                               instance_id=instance_id, table_url=table_url), 502 if error else 200

    def checked(instance_id):
        if not UUID_RE.match(instance_id):
            abort(404)
        return instance_id.lower()

    @bp.get("/")
    def index():
        return render("migrations/index.html")

    @bp.get("/table")
    def table():
        """The table alone, which the page fetches every REFRESH_SECONDS seconds."""
        return render("migrations/_table.html")

    @bp.get("/instance/<instance_id>")
    def instance(instance_id):
        """Every migration Nova has on record for one instance."""
        return render("migrations/index.html", checked(instance_id))

    @bp.get("/instance/<instance_id>/table")
    def instance_table(instance_id):
        return render("migrations/_table.html", checked(instance_id))

    @bp.get("/api/migrations")
    def api_migrations():
        data, error = load(backend)
        if error:
            return jsonify({"error": error}), 502
        return jsonify(data)

    @bp.get("/api/instance/<instance_id>")
    def api_instance(instance_id):
        data, error = load(backend, checked(instance_id))
        if error:
            return jsonify({"error": error}), 502
        return jsonify(data)

    return bp


def _make_backend(client):
    from .backend import MigrationBackend

    return MigrationBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="migrations",
    title="Migration Status",
    nav="Migrations",
    description="Live, cold, resize and evacuation migrations of the last 24 hours, with source and "
                "destination hypervisors: running in green, queued in yellow, failed in red. Refreshes "
                "every 30 seconds.",
    needs="Nova admin (listing migrations is admin-only by default; instance names need reading servers "
          "in every project).",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Querying Nova for recent migrations…",
)
