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

"""Octavia load balancer visualiser tool, mounted at ``/octavia/``.

Look up a load balancer by VIP, floating IP or DNS name and draw its
listeners, pools, health monitors and members. Uses the suite's shared
OpenStack connection; ``OSVIZ_HORIZON_URL`` adds Horizon links to member
instances (see :mod:`osviz` for configuration).
"""

import logging

from flask import Blueprint, current_app, jsonify, render_template, request

from osviz.tools import Tool

from . import viewmodel
from .resolve import InvalidQuery, ResolutionError, resolve

log = logging.getLogger(__name__)


def lookup(backend, query):
    """Resolve ``query`` and fetch topologies.

    Returns ``(result, status)`` where ``result`` has ``query``, ``kind``,
    ``addresses``, ``topologies`` and ``error`` keys.
    """
    result = {"query": query, "kind": None, "addresses": [], "topologies": [], "error": None}
    try:
        result["kind"], result["addresses"] = resolve(query)
    except InvalidQuery as exc:
        result["error"] = str(exc)
        return result, 400
    except ResolutionError as exc:
        result["error"] = str(exc)
        return result, 404

    try:
        result["topologies"] = backend.lookup(result["addresses"])
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth failure to the user
        log.exception("OpenStack lookup failed for %s", result["addresses"])
        backend.reset()
        result["error"] = f"OpenStack query failed: {exc}"
        return result, 502

    if not result["topologies"]:
        result["error"] = (
            f"No Octavia load balancer has {', '.join(result['addresses'])} "
            "as its VIP or as a floating IP on its VIP port."
        )
        return result, 404
    return result, 200


def blueprint(backend):
    bp = Blueprint("octavia", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    @bp.get("/")
    def index():
        query = request.args.get("q", "").strip()
        if not query:
            return render_template("octavia/index.html", query="", result=None, diagrams=[])
        result, status = lookup(backend, query)
        horizon = current_app.config.get("OSVIZ_HORIZON_URL")
        diagrams = [viewmodel.build(t, horizon) for t in result["topologies"]]
        return render_template("octavia/index.html", query=query, result=result,
                               diagrams=diagrams), status

    @bp.get("/api/lookup")
    def api_lookup():
        result, status = lookup(backend, request.args.get("q", ""))
        return jsonify(result), status

    return bp


def _make_backend(client):
    from .backend import OpenStackBackend

    return OpenStackBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="octavia",
    title="Octavia Visualisation",
    nav="Load balancers",
    description="Look up a load balancer by VIP, floating IP or DNS name and see its listeners, "
                "L7 policies, pools, health monitors and members, down to the instances behind them.",
    needs="Octavia, Neutron and Nova read access in the projects you look up "
          "(cloud-wide reader or admin for any project).",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Opening the load balancer tool…",
)
