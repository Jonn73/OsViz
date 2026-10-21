"""Octavia load balancer visualiser.

Configuration (environment variables):

``OS_CLOUD`` / ``OS_*``
    Standard openstacksdk settings (``clouds.yaml`` entry or env credentials).
``OCTAVIA_VIZ_CLOUD``
    Cloud name from ``clouds.yaml``; overrides ``OS_CLOUD``.
``OCTAVIA_VIZ_REGION``
    Region name, if the cloud has several.
``OCTAVIA_VIZ_MOCK``
    Set to ``1`` to serve built-in demo data instead of querying OpenStack.
``OCTAVIA_VIZ_HORIZON_URL``
    Horizon base URL (e.g. ``https://horizon.example.com/dashboard``); adds a
    link from each pool member to its instance in Horizon.
``OCTAVIA_VIZ_DEBUG``
    ``1`` logs every OpenStack API request; ``http`` also logs full
    request/response headers and bodies (see :mod:`octavia_viz.apilog`).
"""

import logging
import os

from flask import Flask, jsonify, render_template, request

from . import apilog, viewmodel
from .resolve import InvalidQuery, ResolutionError, resolve

log = logging.getLogger(__name__)


def _make_backend():
    if os.environ.get("OCTAVIA_VIZ_MOCK", "").lower() in ("1", "true", "yes"):
        from .mock import MockBackend

        return MockBackend()
    from .backend import OpenStackBackend

    return OpenStackBackend(
        cloud=os.environ.get("OCTAVIA_VIZ_CLOUD"),
        region=os.environ.get("OCTAVIA_VIZ_REGION"),
        debug=apilog.parse_mode(os.environ.get("OCTAVIA_VIZ_DEBUG")),
    )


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


def create_app(backend=None):
    app = Flask(__name__)
    app.config["BACKEND"] = backend or _make_backend()
    app.config["HORIZON_URL"] = os.environ.get("OCTAVIA_VIZ_HORIZON_URL") or None

    @app.get("/")
    def index():
        query = request.args.get("q", "").strip()
        if not query:
            return render_template("index.html", query="", result=None, diagrams=[])
        result, status = lookup(app.config["BACKEND"], query)
        diagrams = [viewmodel.build(t, app.config["HORIZON_URL"]) for t in result["topologies"]]
        return render_template("index.html", query=query, result=result, diagrams=diagrams), status

    @app.get("/api/lookup")
    def api_lookup():
        result, status = lookup(app.config["BACKEND"], request.args.get("q", ""))
        return jsonify(result), status

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    return app
