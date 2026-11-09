"""Resource inventory tool, mounted at ``/resources/``.

Shows the Placement inventory of every hypervisor as a grid of cells sorted
by name: each resource class (vCPUs, memory, disk, and any others such as
vGPUs) with its capacity, use and allocation ratio, plus nested providers.
``?filter=`` (and the page's filter box) shows only hypervisors whose name
or compute host contains the text. Uses the suite's shared OpenStack
connection (see :mod:`osviz` for configuration).
"""

import logging

from flask import Blueprint, jsonify, render_template, request

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)

MAX_FILTER = 200


def load(backend):
    """Return ``(inventory, error)``; failures reset the connection for the next try."""
    try:
        return backend.inventory(), None
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
        log.exception("Resource inventory failed")
        backend.reset()
        return None, f"OpenStack query failed: {exc}"


def blueprint(backend):
    bp = Blueprint("resources", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    @bp.get("/")
    def index():
        filter_text = request.args.get("filter", "").strip()[:MAX_FILTER]
        inventory, error = load(backend)
        view = viewmodel.build(inventory, filter_text) if inventory else None
        return (render_template("resources/index.html", view=view, error=error, filter=filter_text),
                502 if error else 200)

    @bp.get("/api/inventory")
    def api_inventory():
        inventory, error = load(backend)
        if error:
            return jsonify({"error": error}), 502
        return jsonify(inventory)

    return bp


def _make_backend(client):
    from .backend import ResourceBackend

    return ResourceBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="resources",
    title="Resource Inventory",
    nav="Resources",
    description="The Placement inventory of every hypervisor in a grid sorted by name: vCPUs, memory, disk "
                "and other resources with capacity, use and allocation ratios. Filter by hypervisor name.",
    needs="Placement admin (resource providers, inventories and usages are admin-only by default), and Nova "
          "admin for hypervisor state.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Reading Placement inventories and usages…",
)
