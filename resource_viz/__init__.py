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

"""Resource inventory tool, mounted at ``/resources/``.

Shows the Placement inventory of every hypervisor as a grid of cells sorted
by name: each resource class (vCPUs, memory, disk, and any others such as
vGPUs) with its capacity, use and allocation ratio, plus nested providers.
``?filter=`` (and the page's filter box) shows only hypervisors whose name
or compute host contains the text. Each hypervisor's name links to
``/resources/hosts/<host>/instances``, the instances on its compute host (like
``openstack server list --all-projects --host <host>``). Uses the suite's shared OpenStack
connection (see :mod:`osviz` for configuration).
"""

import logging
import re

from flask import Blueprint, abort, jsonify, redirect, render_template, request

from osviz import without_refresh

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)

MAX_FILTER = 200
# Nova compute service host names (letters, digits, dots, hyphens, underscores).
HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")


def load(backend, refresh=False):
    """Return ``(inventory, error)``; failures reset the connection for the next try."""
    try:
        return backend.inventory(refresh=refresh), None
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
        log.exception("Resource inventory failed")
        backend.reset()
        return None, f"OpenStack query failed: {exc}"


def load_instances(backend, host, refresh=False):
    """Return ``(listing, error)`` for the instances on ``host``."""
    try:
        return backend.instances(host, refresh=refresh), None
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
        log.exception("Instance list for %s failed", host)
        backend.reset()
        return None, f"OpenStack query failed: {exc}"


def _host(host):
    if not HOST_RE.fullmatch(host):
        abort(404)
    return host


def blueprint(backend):
    bp = Blueprint("resources", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    @bp.get("/")
    def index():
        filter_text = request.args.get("filter", "").strip()[:MAX_FILTER]
        refresh = bool(request.args.get("refresh"))
        inventory, error = load(backend, refresh)
        if refresh and not error:
            return redirect(without_refresh())
        view = viewmodel.build(inventory, filter_text) if inventory else None
        return (render_template("resources/index.html", view=view, error=error, filter=filter_text),
                502 if error else 200)

    @bp.get("/api/inventory")
    def api_inventory():
        inventory, error = load(backend)
        if error:
            return jsonify({"error": error}), 502
        return jsonify(inventory)

    @bp.get("/hosts/<host>/instances")
    def host_instances(host):
        refresh = bool(request.args.get("refresh"))
        listing, error = load_instances(backend, _host(host), refresh)
        if refresh and not error:
            return redirect(without_refresh())
        view = viewmodel.instances(listing) if listing else None
        filter_text = request.args.get("filter", "").strip()[:MAX_FILTER]
        return (render_template("resources/instances.html", host=host, view=view, error=error, filter=filter_text),
                502 if error else 200)

    @bp.get("/api/hosts/<host>/instances")
    def api_host_instances(host):
        listing, error = load_instances(backend, _host(host))
        if error:
            return jsonify({"error": error}), 502
        return jsonify(listing)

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
          "admin for hypervisor state and each host's instances (all projects); image names need Glance read.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Reading Placement inventories and usages…",
)
