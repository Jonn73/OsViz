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

"""OpenSearch log search tool, mounted at ``/logs/``.

Search the cloud's logs in OpenSearch by host (a hypervisor or control node,
which the host box suggests from OpenStack as you type), program (chosen from
a list), regular expression and time range (the last 24 hours unless changed).
OpenSearch is reached with ``opensearchpy`` and the settings in its own file
(URL, optional credentials, index, fields and the program list); host names
come from the suite's shared OpenStack connection (see :mod:`osviz`).

``OSVIZ_OPENSEARCH_CONFIG``
    The OpenSearch settings file (default ``/etc/osviz/opensearch.yaml``; see
    :mod:`logs_viz.config` and ``deploy/opensearch.yaml.example``).
``OSVIZ_DEBUG``
    Also logs every OpenSearch request as a ``curl`` command (logger
    ``osviz.opensearch``, credentials replaced by placeholders); ``http`` adds
    the response bodies (see :mod:`logs_viz.backend`).
"""

import datetime
import logging
import os
import re

from flask import Blueprint, jsonify, render_template, request

from osviz.tools import Tool

from . import viewmodel
from .backend import ALL_PROGRAMS, DEFAULT_MODE, DEFAULT_RANGE, MODES, RANGES, SearchError

log = logging.getLogger(__name__)

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
MAX_PATTERN = 990  # OpenSearch's index.max_regex_length is 1000, and the pattern is wrapped in .*( ).*


CUSTOM = "custom"
SEARCH_KEYS = ("host", "program", "q", "range")


def parse_time(value):
    """A ``datetime-local`` value (UTC) as an ISO timestamp for OpenSearch, or None if it isn't one."""
    try:
        t = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if t.tzinfo:
        t = t.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return t.isoformat(timespec="seconds") + "Z"


def blank_form():
    return {"host": "", "program": ALL_PROGRAMS, "q": "", "mode": DEFAULT_MODE, "range": DEFAULT_RANGE,
            "from": "", "to": "",
            "ci": True, "start": f"now-{DEFAULT_RANGE}", "end": "now"}


def parse_args(args, programs):
    """The search form's fields from ``args``: ``(form, error)``.

    ``form["start"]`` and ``form["end"]`` are the OpenSearch dates to search between.
    """
    form = {
        "host": args.get("host", "").strip(),
        "program": args.get("program", "").strip() or ALL_PROGRAMS,
        "q": args.get("q", "").strip(),
        "mode": args.get("mode", DEFAULT_MODE),
        "range": args.get("range", DEFAULT_RANGE),
        "from": args.get("from", "").strip(),
        "to": args.get("to", "").strip(),
        # A checkbox: absent when unticked, so the form also sends a hidden "ci=0".
        "ci": args.getlist("ci")[-1:] != ["0"],
        "start": f"now-{DEFAULT_RANGE}",
        "end": "now",
    }
    if form["range"] == CUSTOM:
        start, end = parse_time(form["from"]), parse_time(form["to"]) if form["to"] else "now"
        if not start:
            return form, "Enter the start of the time range (UTC)."
        if not end:
            return form, "The end of the time range is not a date and time."
        if end != "now" and end <= start:
            return form, "The end of the time range must be after its start."
        form["start"], form["end"] = start, end
    elif form["range"] in RANGES:
        form["start"] = f"now-{form['range']}"
    else:
        return form, f"Unknown time range {form['range']!r}."
    if form["mode"] not in MODES:
        return form, f"Unknown search mode {form['mode']!r}."
    if form["program"] != ALL_PROGRAMS and form["program"] not in programs:
        return form, f"Unknown program {form['program']!r}: choose one from the list."
    if form["host"] and not HOST_RE.match(form["host"]):
        return form, "That is not a valid host name."
    if len(form["q"]) > MAX_PATTERN or any(ord(c) < 32 for c in form["q"]):
        return form, f"The search text must be one line of at most {MAX_PATTERN} characters."
    return form, None


def describe_range(form):
    """``the last 24 hours`` or ``2026-10-27 09:00 to now (UTC)``, for the result summary."""
    if form["range"] in RANGES:
        return f"the last {RANGES[form['range']]}"
    end = "now" if form["end"] == "now" else form["end"].replace("T", " ").removesuffix("Z")
    return f"{form['start'].replace('T', ' ').removesuffix('Z')} to {end} (UTC)"


def link_args(form):
    """The query string for a link to this search (with ``host`` or ``program`` replaced by the caller)."""
    args = {"host": form["host"], "program": form["program"], "q": form["q"], "mode": form["mode"],
            "range": form["range"],
            "ci": 1 if form["ci"] else 0}
    if form["range"] == CUSTOM:
        args.update({"from": form["from"], "to": form["to"]})
    return args


def search(backend, args):
    """Run the search described by ``args``: ``(form, result, error, status)``."""
    form, error = parse_args(args, backend.programs())
    if error:
        return form, None, error, 400
    try:
        result = backend.search(form["host"] or None, form["program"], form["q"] or None, form["start"],
                                form["end"], form["ci"], form["mode"])
    except SearchError as exc:
        return form, None, str(exc), exc.status
    except Exception as exc:  # noqa: BLE001 - surface anything unexpected to the user
        log.exception("Log search failed")
        return form, None, f"Log search failed: {exc}", 502
    return form, result, None, 200


def blueprint(backend):
    bp = Blueprint("logs", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    def page(form, view=None, error=None, status=200):
        return render_template("logs/index.html", form=form, view=view, error=error, ranges=RANGES,
                               custom=CUSTOM, modes=MODES, programs=backend.programs(), all_programs=ALL_PROGRAMS,
                               range_text=describe_range(form), link_args=link_args(form),
                               message_label=(backend.describe() or {}).get("message_field", "Payload")
                               .removesuffix(".keyword"),
                               problem=backend.problem(),
                               settings=backend.describe()), status

    @bp.get("/")
    def index():
        if not any(k in request.args for k in SEARCH_KEYS):
            return page(blank_form())
        form, result, error, status = search(backend, request.args)
        return page(form, viewmodel.build(result) if result else None, error, status)

    @bp.get("/api/search")
    def api_search():
        form, result, error, status = search(backend, request.args)
        return jsonify({"query": form, "result": result, "error": error}), status

    @bp.get("/api/hosts")
    def api_hosts():
        try:
            found = backend.suggest(request.args.get("q", "")[:253])
        except Exception as exc:  # noqa: BLE001 - suggestions are a convenience; report and carry on
            log.exception("Listing hosts for suggestions failed")
            backend.reset()
            return jsonify({"hosts": [], "warnings": [], "error": f"OpenStack query failed: {exc}"}), 502
        return jsonify({**found, "error": None})

    return bp


def _make_backend(client):
    from osviz import apilog

    from .backend import LogBackend

    return LogBackend(client, debug=apilog.parse_mode(os.environ.get("OSVIZ_DEBUG")))


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="logs",
    title="Log search",
    nav="Logs",
    description="Search the cloud's logs in OpenSearch by hypervisor or control node (suggested as you type), "
                "program, regular expression and time range.",
    needs="The OpenSearch REST API URL (and credentials, if it needs any) in /etc/osviz/opensearch.yaml. Host "
          "suggestions list Nova compute services, Neutron agents and Cinder services (admin-only by default).",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Opening the log search…",
)
