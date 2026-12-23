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

"""Flavour tool, mounted at ``/flavors/``.

Groups Nova flavours named ``<type>.<size>`` by type, with the other names
in a "Special cases" group, and shows each group's flavours by size with
bars for vCPUs, RAM and disk relative to the group's largest. Each flavour
opens a popup (``/flavors/flavor/panel?id=``, also a page at
``/flavors/flavor?id=``) listing the hypervisors whose aggregates satisfy its
``aggregate_instance_extra_specs`` (Nova's AggregateInstanceExtraSpecsFilter).
Uses the suite's shared OpenStack connection (see :mod:`osviz`).
"""

import logging
import threading
import time

from flask import Blueprint, jsonify, redirect, render_template, request

from osviz import without_refresh

from osviz.tools import Tool

from . import viewmodel

log = logging.getLogger(__name__)

# The popups reuse the inventory the page was built from for this long (per worker),
# instead of reading flavours, aggregates and hypervisors again for each one.
POPUP_REUSE_SECONDS = 300


def blueprint(backend):
    bp = Blueprint("flavors", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")
    last = {"at": 0.0, "inventory": None}
    lock = threading.Lock()

    def load(reuse=False, refresh=False):
        """``(inventory, error)``; ``reuse`` accepts the last inventory if it is recent."""
        with lock:
            if reuse and last["inventory"] is not None and time.monotonic() - last["at"] < POPUP_REUSE_SECONDS:
                return last["inventory"], None
        try:
            inventory = backend.inventory(refresh=refresh)
        except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
            log.exception("Flavour inventory failed")
            backend.reset()
            return None, f"OpenStack query failed: {exc}"
        with lock:
            last.update(at=time.monotonic(), inventory=inventory)
        return inventory, None

    @bp.get("/")
    def index():
        refresh = bool(request.args.get("refresh"))
        inventory, error = load(refresh=refresh)
        if refresh and not error:
            return redirect(without_refresh())
        view = viewmodel.build(inventory) if inventory else None
        return render_template("flavors/index.html", view=view, error=error), 502 if error else 200

    def flavor_view(template):
        flavor_id = request.args.get("id", "")
        inventory, error = load(reuse=True)
        if error:
            return render_template(template, d=None, error=error, flavor_id=flavor_id), 502
        d = viewmodel.detail(inventory, flavor_id)
        if d is None:
            return render_template(template, d=None, error=f"No flavour with ID {flavor_id!r}.",
                                   flavor_id=flavor_id), 404
        return render_template(template, d=d, error=None, flavor_id=flavor_id)

    @bp.get("/flavor")
    def flavor():
        return flavor_view("flavors/flavor.html")

    @bp.get("/flavor/panel")
    def flavor_panel():
        return flavor_view("flavors/_flavor.html")

    @bp.get("/api/inventory")
    def api_inventory():
        inventory, error = load()
        if error:
            return jsonify({"error": error}), 502
        return jsonify(inventory)

    return bp


def _make_backend(client):
    from .backend import FlavorBackend

    return FlavorBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="flavors",
    title="Flavours",
    nav="Flavours",
    description="Flavours grouped by type and size, with their vCPUs, RAM and disk side by side, how many "
                "instances use each, and the hypervisors each one can use under its "
                "aggregate_instance_extra_specs.",
    needs="Nova admin: private flavours, aggregates, hypervisors and every project's instances "
          "(without them, only flavours are shown).",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Reading flavours, aggregates, hypervisors and instances…",
)
