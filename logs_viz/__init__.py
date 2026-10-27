"""OpenSearch log search tool, mounted at ``/logs/``.

Search the cloud's logs in OpenSearch with a regular expression, optionally
limited to one hypervisor or control node; the host box suggests the hosts
OpenStack knows as you type. OpenSearch is reached with a username and
password (or an API key) from its own configuration file; host names come from the suite's shared OpenStack
connection (see :mod:`osviz`).

``OSVIZ_OPENSEARCH_CONFIG``
    The OpenSearch settings file (default ``/etc/osviz/opensearch.yaml``; see
    :mod:`logs_viz.config` and ``deploy/opensearch.yaml.example``).
``OSVIZ_DEBUG``
    Also logs every OpenSearch request as a ``curl`` command (logger
    ``osviz.opensearch``, credentials replaced by placeholders); ``http`` adds
    the response bodies (see :mod:`logs_viz.backend`).
"""

import logging
import os
import re

from flask import Blueprint, jsonify, render_template, request

from osviz.tools import Tool

from . import viewmodel
from .backend import DEFAULT_WINDOW, WINDOWS, SearchError

log = logging.getLogger(__name__)

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
MAX_PATTERN = 990  # OpenSearch's index.max_regex_length is 1000, and the pattern is wrapped in .*( ).*


def parse_args(args):
    """The search form's fields from ``args``: ``(form, error)``."""
    form = {
        "host": args.get("host", "").strip(),
        "q": args.get("q", "").strip(),
        "window": args.get("window", DEFAULT_WINDOW),
        # A checkbox: absent when unticked, so the form also sends a hidden "ci=0".
        "ci": args.getlist("ci")[-1:] != ["0"],
    }
    if form["window"] not in WINDOWS:
        return form, f"Unknown time window {form['window']!r}."
    if form["host"] and not HOST_RE.match(form["host"]):
        return form, "That is not a valid host name."
    if len(form["q"]) > MAX_PATTERN or any(ord(c) < 32 for c in form["q"]):
        return form, f"The regular expression must be one line of at most {MAX_PATTERN} characters."
    if not form["host"] and not form["q"]:
        return form, "Enter a host, a regular expression, or both."
    return form, None


def search(backend, args):
    """Run the search described by ``args``: ``(form, result, error, status)``."""
    form, error = parse_args(args)
    if error:
        return form, None, error, 400
    try:
        result = backend.search(form["host"] or None, form["q"] or None, form["window"], form["ci"])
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
        return render_template("logs/index.html", form=form, view=view, error=error, windows=WINDOWS,
                               problem=backend.problem(), settings=backend.describe()), status

    @bp.get("/")
    def index():
        if not any(k in request.args for k in ("host", "q")):
            return page({"host": "", "q": "", "window": DEFAULT_WINDOW, "ci": True})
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
    description="Search the cloud's logs in OpenSearch with a regular expression, optionally limited to one "
                "hypervisor or control node, which the host box suggests as you type.",
    needs="An OpenSearch user (or API key) that may read the log indices, in /etc/osviz/opensearch.yaml. Host "
          "suggestions list Nova compute services, Neutron agents and Cinder services (admin-only by default).",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Opening the log search…",
)
