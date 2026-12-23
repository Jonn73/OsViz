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

"""Nova host aggregate visualiser tool, mounted at ``/aggregates/``.

Shows every host aggregate, and lists the hypervisors in one when it is
selected; hypervisors in no aggregate are grouped as ``unassigned``. Uses the
suite's shared OpenStack connection (see :mod:`osviz` for configuration).
"""

import logging

from flask import Blueprint, jsonify, redirect, render_template, request

from osviz import without_refresh

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)


def load(backend, refresh=False):
    """Return ``(inventory, error)``; failures reset the connection for the next try."""
    try:
        return backend.inventory(refresh=refresh), None
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
        log.exception("Aggregate inventory failed")
        backend.reset()
        return None, f"OpenStack query failed: {exc}"


def blueprint(backend):
    bp = Blueprint("aggregates", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    @bp.get("/")
    def index():
        refresh = bool(request.args.get("refresh"))
        inventory, error = load(backend, refresh)
        if refresh and not error:
            return redirect(without_refresh())
        view = viewmodel.build(inventory, request.args.get("show")) if inventory else None
        return render_template("aggregates/index.html", view=view, error=error), 502 if error else 200

    @bp.get("/api/inventory")
    def api_inventory():
        inventory, error = load(backend)
        if error:
            return jsonify({"error": error}), 502
        return jsonify(inventory)

    return bp


def _make_backend(client):
    from .backend import AggregateBackend

    return AggregateBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="aggregates",
    title="Aggregate Capacity",
    nav="Aggregates",
    description="Every Nova host aggregate with its capacity and hypervisor health; select one to list "
                "its hypervisors. Hypervisors in no aggregate are grouped as unassigned.",
    needs="Nova admin (listing aggregates, hypervisors and compute services is admin-only by default).",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Querying Nova for aggregates, hypervisors and compute services…",
)
