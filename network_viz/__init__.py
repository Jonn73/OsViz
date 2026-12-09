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

"""Provider network command builder, mounted at ``/networks/``.

Writes the ``openstack`` commands that create a VLAN provider network (the
VLAN must already exist on the physical network), its subnet, and an
``access_as_shared`` RBAC policy for each chosen project, ready to paste into
a shell with admin credentials. When a network already uses the VLAN, the
commands modify it to match the form instead. It creates nothing itself:
OpenStack is only read, for the project list, the existing network and to
warn about a name or prefix already in use.

The defaults (physical network, DNS servers, DHCP, names) come from the
``networks:`` section of the suite's settings file, ``OSVIZ_CONFIG`` (default
``/etc/osviz/osviz.yaml``; see :mod:`osviz.settings` and
``deploy/osviz.yaml.example``).
"""

import logging

from flask import Blueprint, jsonify, redirect, render_template, request

from osviz import without_refresh
from osviz.settings import SettingsError, SettingsFile
from osviz.tools import Tool

from . import commands

log = logging.getLogger(__name__)


def load_defaults(settings):
    """``(Defaults, problem)``: a bad settings file falls back to the built-in defaults, with the problem."""
    try:
        return commands.defaults(settings.section("networks")), None
    except (SettingsError, commands.DefaultsError) as exc:
        log.warning("Network defaults: %s", exc)
        return commands.Defaults(), f"The network defaults couldn't be read, so built-in ones are used: {exc}"


def blueprint(backend, settings=None):
    bp = Blueprint("networks", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    def context(refresh=False):
        settings_file = settings or SettingsFile.shared()
        d, problem = load_defaults(settings_file)
        warnings = [problem] if problem else []
        projects = fetched_at = None
        try:
            p = backend.projects(refresh=refresh)
            projects, fetched_at = p["projects"], p["fetched_at"]
            warnings += p["warnings"]
        except Exception as exc:  # noqa: BLE001 - the commands can still be written for project IDs
            log.exception("Listing projects failed")
            backend.reset()
            warnings.append(f"Projects couldn't be listed, so none can be chosen: {exc}")
        try:
            existing = backend.existing(refresh=refresh)
        except Exception as exc:  # noqa: BLE001 - only the clash warnings are lost
            log.exception("Listing networks failed")
            existing = None
            warnings.append(f"Networks and subnets couldn't be listed, so VLANs, names and prefixes already in use "
                            f"aren't checked: {exc}")
        form = commands.form_from(request.args, d)
        result = commands.build(form, d, existing, projects)
        choices = sorted(((pid, name) for pid, name in (projects or {}).items()),
                         key=lambda p: (p[0] not in form["projects"], (p[1] or "").lower(), p[0]))
        return {"form": form, "defaults": d, "result": result, "projects": choices, "fetched_at": fetched_at,
                "warnings": warnings, "settings_path": settings_file.path}

    @bp.get("/")
    def index():
        refresh = bool(request.args.get("refresh"))
        ctx = context(refresh)
        if refresh:
            return redirect(without_refresh())
        return render_template("networks/index.html", **ctx)

    @bp.get("/commands")
    def commands_panel():
        """The commands alone, which the page fetches as the form changes."""
        return render_template("networks/_output.html", **context())

    @bp.get("/api/commands")
    def api_commands():
        ctx = context()
        r = ctx["result"]
        return jsonify({"commands": [c["text"] for c in r["commands"]], "script": r["script"],
                        "missing": r["missing"], "errors": r["errors"], "warnings": ctx["warnings"] + r["warnings"],
                        "notes": r["notes"], "mode": r["mode"], "existing": r["existing"]}), \
            400 if r["missing"] or r["errors"] else 200

    return bp


def _make_backend(client):
    from .backend import NetworkBackend

    return NetworkBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="networks",
    title="Provider Network Commands",
    nav="New network",
    description="The openstack commands that create a VLAN provider network (the VLAN must already exist on "
                "the physical network), its subnet and RBAC sharing with chosen projects, to paste into a shell "
                "with admin credentials, or modify the network already on that VLAN. Nothing is changed here.",
    needs="Keystone project list and Neutron network/subnet listing with provider attributes (admin); running "
          "the commands needs Neutron admin.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Reading projects and networks…",
)
