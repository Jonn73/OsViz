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

"""Bare metal tool, mounted at ``/baremetal/``.

Lists every Ironic node, and shows one node as a card
(``/baremetal/node/<UUID or name>``): the hardware it is (manufacturer, model,
serial number, firmware, CPUs, memory, disks and NICs from the inspection),
its management controller (BMC) derived from ``driver_info`` with a link to
the BMC's web interface and the ``ipmitool``/Redfish commands to reach it, its
state, the instance on it, its ports with the switch ports they are cabled to,
conductor, drivers, firmware and BIOS settings, and every raw field.

``?q=`` searches by node UUID or name, instance UUID, MAC address or BMC
address. ``/baremetal/instance/<instance UUID>`` redirects to the card of the
node running that instance; every tool links instances on bare metal here
(``osviz/_baremetal.html``, :func:`osviz.ironic.node_of`).

Uses the suite's shared OpenStack connection (see :mod:`osviz`); Ironic lists
every node only to admins (or system readers).
"""

import logging
import re

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for

from osviz.tools import Tool

from . import viewmodel
from .backend import InvalidQuery

log = logging.getLogger(__name__)

# Ironic node names (RFC 3986 unreserved characters) and UUIDs.
NODE_ID_RE = re.compile(r"[A-Za-z0-9._~-]{1,255}")


def _failed(backend, what, exc):
    log.exception("%s failed", what)
    backend.reset()
    return f"OpenStack query failed: {exc}"


def blueprint(backend):
    bp = Blueprint("baremetal", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    def search(query):
        """``(result, error, status)`` for a search."""
        try:
            return backend.find(query), None, 200
        except InvalidQuery as exc:
            return None, str(exc), 400
        except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure
            return None, _failed(backend, f"Bare metal search for {query!r}", exc), 502

    @bp.get("/")
    def index():
        query = request.args.get("q", "").strip()
        if query:
            result, error, status = search(query)
            if result and len(result["nodes"]) == 1:
                return redirect(url_for("baremetal.node", node_id=result["nodes"][0]["uuid"]))
            if result and not result["nodes"]:
                error, status = f"No bare metal node matches {query!r}.", 404
            rows = viewmodel.list_rows(result["nodes"]) if result else []
            for r in rows:
                r["matched_by"] = result["matched_by"].get(r["uuid"])
            return render_template("baremetal/index.html", query=query, rows=rows, totals=None, error=error), status
        try:
            nodes = backend.nodes()
        except Exception as exc:  # noqa: BLE001
            return render_template("baremetal/index.html", query="", rows=[], totals=None,
                                   error=_failed(backend, "Listing bare metal nodes", exc)), 502
        rows = viewmodel.list_rows(nodes)
        return render_template("baremetal/index.html", query="", rows=rows, totals=viewmodel.totals(rows), error=None)

    def load(node_id):
        if not NODE_ID_RE.fullmatch(node_id):
            abort(404)
        try:
            data = backend.node(node_id)
        except Exception as exc:  # noqa: BLE001
            return None, _failed(backend, f"Reading bare metal node {node_id}", exc), 502
        if data is None:
            return None, f"Ironic has no node {node_id!r} (or the credential can't see it).", 404
        return data, None, 200

    @bp.get("/node/<node_id>")
    def node(node_id):
        data, error, status = load(node_id)
        view = viewmodel.card(data) if data else None
        return render_template("baremetal/node.html", node_id=node_id, view=view, error=error), status

    @bp.get("/instance/<uuid:server_id>")
    def instance(server_id):
        """The card of the node running the instance."""
        server_id = str(server_id)
        try:
            node_id = backend.by_instance(server_id)
        except Exception as exc:  # noqa: BLE001
            return render_template("baremetal/node.html", node_id=server_id, view=None,
                                   error=_failed(backend, f"Finding the node of instance {server_id}", exc)), 502
        if not node_id:
            return render_template("baremetal/node.html", node_id=server_id, view=None, error=(
                f"No bare metal node runs instance {server_id}: it isn't on bare metal, or the credential "
                "can't see the node.")), 404
        return redirect(url_for("baremetal.node", node_id=node_id))

    @bp.get("/api/nodes")
    def api_nodes():
        query = request.args.get("q", "").strip()
        if query:
            result, error, status = search(query)
            return jsonify(result or {"query": query, "error": error}), status
        try:
            return jsonify(backend.nodes())
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": _failed(backend, "Listing bare metal nodes", exc)}), 502

    @bp.get("/api/node/<node_id>")
    def api_node(node_id):
        data, error, status = load(node_id)
        if error:
            return jsonify({"error": error}), status
        return jsonify({**data, "bmc": viewmodel.bmc(data["node"], data.get("inventory"))})

    return bp


def _make_backend(client):
    from .backend import BaremetalBackend

    return BaremetalBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="baremetal",
    title="Bare Metal",
    nav="Bare metal",
    description="Every Ironic node, and a card per node: the real hardware (model, serial number, CPUs, "
                "memory, disks, NICs), its BMC with a link to the management interface, state, the instance "
                "on it and the switch ports it is cabled to. Instances on bare metal link here from every tool.",
    needs="Ironic read access to every node (admin or system reader), ironic-inspector for older inspection "
          "data, and Nova, Neutron and Keystone reads for the instance, its ports and project.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Listing the bare metal nodes from Ironic…",
)
