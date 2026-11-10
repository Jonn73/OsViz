"""OpenStack Visualiser: a portal page plus one tool per sub-path.

``create_app()`` builds one Flask app with one shared OpenStack connection,
mounts every tool from :mod:`osviz.tools` at ``/<slug>/`` and serves the
portal at ``/``.

Configuration (environment variables, shared by all tools):

``OS_CLOUD`` / ``OS_*``
    Standard openstacksdk settings (``clouds.yaml`` entry or env credentials).
``OSVIZ_CLOUD``
    Cloud name from ``clouds.yaml``; overrides ``OS_CLOUD``.
``OSVIZ_REGION``
    Region name, if the cloud has several.
``OSVIZ_MOCK``
    ``1`` serves built-in demo data in every tool instead of querying OpenStack.
``OSVIZ_DEBUG``
    ``1`` logs every OpenStack API request; ``http`` also logs full
    request/response headers and bodies (see :mod:`osviz.apilog`).
``OSVIZ_TOOLS``
    Comma-separated tool slugs to enable (default: all), e.g. ``octavia``.
``OSVIZ_MOCK_DELAY``
    Seconds the demo backends take to "query OpenStack" (default 0), to see
    the loading screens in demo mode.
``OSVIZ_HORIZON_URL``
    Horizon base URL (e.g. ``https://horizon.example.com/dashboard``); tools
    link resources to their Horizon pages.
``OSVIZ_SNMP_CONFIG``
    SNMP settings file for the hypervisors' kernel versions (default
    ``/etc/osviz/snmp.yaml``; see :mod:`osviz.snmp` and
    ``deploy/snmp.yaml.example``). Without it, SNMP is off.
``OSVIZ_STATE_DIR``
    Where the permanent kernel version history is kept (default: systemd's
    ``$STATE_DIRECTORY``, else ``~/.local/state/osviz``; see
    :mod:`osviz.kernel_history`).
"""

import logging
import os

from flask import Flask, redirect, render_template, request, url_for
from werkzeug.security import safe_join

from . import apilog, console as console_mod, tools as tool_registry
from .client import OpenStackClient

log = logging.getLogger(__name__)


def mock_delay():
    """``OSVIZ_MOCK_DELAY`` in seconds: how slow the demo backends pretend OpenStack is."""
    try:
        return max(float(os.environ.get("OSVIZ_MOCK_DELAY") or 0), 0.0)
    except ValueError:
        return 0.0


def static_version(app, endpoint, values):
    """Add ``v=<mtime>`` to ``url_for`` links to the suite's and the tools' static files."""
    if not (endpoint == "static" or endpoint.endswith(".static")) or "v" in values:
        return
    filename = values.get("filename")
    blueprint = app.blueprints.get(endpoint.rsplit(".", 1)[0]) if endpoint != "static" else None
    folder = blueprint.static_folder if blueprint else app.static_folder
    path = safe_join(folder, filename) if folder and filename else None
    try:
        values["v"] = int(os.stat(path).st_mtime) if path else None
    except OSError:
        pass
    if values.get("v") is None:
        values.pop("v", None)


def _truthy(value):
    return (value or "").strip().lower() in ("1", "true", "yes")


def create_app(backends=None, mock=None, tools=None, console=None):
    """Build the app.

    ``backends`` maps tool slugs to ready-made backends (tests use this).
    ``mock`` forces demo data on or off (default: ``OSVIZ_MOCK``). ``tools``
    restricts the mounted tools to these slugs (default: ``OSVIZ_TOOLS`` or all).
    ``console`` is the instance console's backend (default: demo or the shared
    client; without either, as when every tool's backend is injected, there is no
    console and no console icons).
    """
    app = Flask(__name__)
    # Tools' static files are served by Flask (nginx proxies everything), so let
    # browsers cache them. Their URLs carry the file's mtime (static_version),
    # so an updated file is fetched at once instead of after the cache expires.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600
    app.url_defaults(lambda endpoint, values: static_version(app, endpoint, values))
    app.config["OSVIZ_HORIZON_URL"] = os.environ.get("OSVIZ_HORIZON_URL") or None
    backends = dict(backends or {})
    mock = _truthy(os.environ.get("OSVIZ_MOCK")) if mock is None else mock
    if tools is None and os.environ.get("OSVIZ_TOOLS"):
        tools = [t.strip() for t in os.environ["OSVIZ_TOOLS"].split(",") if t.strip()]

    enabled = [t for t in tool_registry.load() if tools is None or t.slug in tools]
    client = None
    if not mock and any(t.slug not in backends for t in enabled):
        client = OpenStackClient(
            cloud=os.environ.get("OSVIZ_CLOUD"),
            region=os.environ.get("OSVIZ_REGION"),
            debug=apilog.parse_mode(os.environ.get("OSVIZ_DEBUG")),
        )

    for tool in enabled:
        backend = backends.get(tool.slug)
        if backend is None:
            backend = tool.make_mock() if mock else tool.make_backend(client)
        app.register_blueprint(tool.blueprint(backend), url_prefix=f"/{tool.slug}")
    app.config["OSVIZ_TOOLS"] = enabled
    app.config["OSVIZ_CLIENT"] = client

    # The instance console (/console/<id>): shared by every tool's instance IDs.
    if console is None:
        console = console_mod.MockConsoleBackend() if mock else (
            console_mod.ConsoleBackend(client) if client else None)
    if console is not None:
        app.register_blueprint(console_mod.blueprint(console), url_prefix="/console")
    # A Jinja global, not only a context variable, so macros imported without context see it.
    app.jinja_env.globals["osviz_console"] = console is not None

    @app.context_processor
    def suite_context():
        cloud, region = client.describe() if client else ("demo data", None)
        return {"osviz_tools": enabled, "osviz_cloud": cloud, "osviz_region": region,
                "osviz_mock": mock}

    @app.get("/")
    def portal():
        # Release 1-2 served the Octavia tool at "/"; keep old ?q= links working.
        if request.args.get("q") and any(t.slug == "octavia" for t in enabled):
            return redirect(url_for("octavia.index", q=request.args["q"]))
        problem = client.problem() if client else None
        return render_template("osviz/portal.html", problem=problem)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "tools": [t.slug for t in enabled]}

    return app
