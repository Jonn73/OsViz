"""Instance migration status tool, mounted at ``/migrations/``.

Lists the Nova migrations (live, cold, resize and evacuation) of the last 24
hours with each instance, its source and destination hypervisor and the
status: running in green, queued in yellow and failed in red, with how long
running ones have been going. The page refreshes the table every
:data:`REFRESH_SECONDS` seconds. Uses the suite's shared OpenStack
connection (see :mod:`osviz` for configuration).
"""

import logging

from flask import Blueprint, jsonify, render_template

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)

REFRESH_SECONDS = 30


def load(backend):
    """Return ``(data, error)``; failures reset the connection for the next try."""
    try:
        return backend.recent(), None
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
        log.exception("Listing migrations failed")
        backend.reset()
        return None, f"OpenStack query failed: {exc}"


def blueprint(backend):
    bp = Blueprint("migrations", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    def render(template):
        data, error = load(backend)
        view = viewmodel.build(data) if data else None
        return render_template(template, view=view, error=error, refresh=REFRESH_SECONDS), 502 if error else 200

    @bp.get("/")
    def index():
        return render("migrations/index.html")

    @bp.get("/table")
    def table():
        """The table alone, which the page fetches every REFRESH_SECONDS seconds."""
        return render("migrations/_table.html")

    @bp.get("/api/migrations")
    def api_migrations():
        data, error = load(backend)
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
    title="Instance migrations",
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
