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

"""Instance network visualiser tool, mounted at ``/instance/``.

Look up an instance by ID or name and draw its ports, networks and subnets,
the routers on those networks, its security groups, attached volumes and
hypervisor, with the nodes that run its routers and DHCP services. A name
shared by several instances gets a list to choose from. Uses the suite's
shared OpenStack connection (see :mod:`osviz` for configuration).
"""

import logging

from flask import Blueprint, current_app, jsonify, render_template, request

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)

MAX_QUERY = 255  # Nova's limit on server names


def lookup(backend, query):
    """Find the instance(s) called ``query`` and, if exactly one, its topology.

    Returns ``(result, status)``; ``result`` has ``query``, ``candidates``,
    ``topology`` and ``error`` keys. Several matches return status 200 with
    ``candidates`` and no topology, for the user to choose from.
    """
    result = {"query": query, "candidates": [], "topology": None, "error": None}
    if not query:
        result["error"] = "Enter an instance ID or name."
        return result, 400
    if len(query) > MAX_QUERY or any(ord(c) < 32 for c in query):
        result["error"] = "That is not a valid instance ID or name."
        return result, 400
    try:
        result["candidates"] = viewmodel.candidates(backend.search(query))
        if len(result["candidates"]) == 1:
            result["topology"] = backend.topology(result["candidates"][0]["id"])
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth failure to the user
        log.exception("OpenStack lookup failed for %r", query)
        backend.reset()
        result["error"] = f"OpenStack query failed: {exc}"
        return result, 502
    if not result["candidates"]:
        result["error"] = f"No instance has the ID or name {query!r} (in the projects this credential can see)."
        return result, 404
    return result, 200


def blueprint(backend):
    bp = Blueprint("instance", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    @bp.get("/")
    def index():
        query = request.args.get("q", "").strip()
        if not query:
            return render_template("instance/index.html", query="", result=None, diagram=None)
        result, status = lookup(backend, query)
        diagram = None
        if result["topology"]:
            diagram = viewmodel.build(result["topology"], current_app.config.get("OSVIZ_HORIZON_URL"))
        return render_template("instance/index.html", query=query, result=result, diagram=diagram), status

    @bp.get("/api/lookup")
    def api_lookup():
        result, status = lookup(backend, request.args.get("q", "").strip())
        return jsonify(result), status

    return bp


def _make_backend(client):
    from .backend import InstanceBackend

    return InstanceBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="instance",
    title="Instance Network Visualisation",
    nav="Instance",
    description="Look up an instance by ID or name and see its ports, networks, subnets and routers, its "
                "security groups and volumes, and the nodes running its hypervisor, routers and DHCP.",
    needs="Nova, Neutron and Cinder read access in the instance's project. Hypervisors, L3 and DHCP "
          "agents and port bindings are admin-only by default.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Opening the instance tool…",
)
