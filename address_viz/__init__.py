"""Instance search tool, mounted at ``/address/``.

Enter an IP address or host name and get the Nova instance(s) it belongs to:
instance ID (linked to the instance tool when that is enabled), name, owner
(the user who created it) and project. Addresses are matched through Neutron
ports (fixed and floating IPs); a host name is resolved through DNS and also
matched against instance names. The ``regex`` mode instead matches instance
names against a regular expression. Every match is listed when there are several.
Uses the suite's shared OpenStack connection (see :mod:`osviz` for
configuration).
"""

import csv
import io
import logging
import re

from flask import Blueprint, Response, jsonify, render_template, request

from osviz.tools import Tool

from .backend import MODES, InvalidQuery

log = logging.getLogger(__name__)

CSV_COLUMNS = (("instance_id", "id"), ("instance_name", "name"), ("owner", "user_name"), ("owner_id", "user_id"),
               ("project", "project_name"), ("project_id", "project_id"), ("status", "status"),
               ("addresses", "addresses"), ("matched_by", "matched_by"))


def _cell(value):
    """A CSV cell; lists joined with spaces, and a leading = + - @ neutralised so spreadsheets don't run it."""
    if isinstance(value, (list, tuple)):
        value = " ".join(str(v) for v in value)
    value = "" if value is None else str(value)
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def to_csv(instances):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([name for name, _key in CSV_COLUMNS])
    for inst in instances:
        writer.writerow([_cell(inst.get(key)) for _name, key in CSV_COLUMNS])
    return out.getvalue()


def csv_filename(query):
    slug = re.sub(r"[^A-Za-z0-9.-]+", "_", query).strip("_.")[:60]
    return f"instances-{slug or 'search'}.csv"


def lookup(backend, query, mode="address"):
    """Return ``(result, status)``.

    ``result`` is the backend's output plus ``error``. Status is 400 for
    invalid input, 404 when nothing matched, 502 when OpenStack failed (the
    connection is then reset), else 200, however many instances matched.
    """
    empty = {"query": query, "kind": None, "addresses": [], "instances": [], "notes": [], "dns_error": None}
    try:
        result = backend.find(query, mode)
    except InvalidQuery as exc:
        return {**empty, "error": str(exc)}, 400
    except Exception as exc:  # noqa: BLE001 - surface any SDK/auth failure to the user
        log.exception("OpenStack lookup failed for %r", query)
        backend.reset()
        return {**empty, "error": f"OpenStack query failed: {exc}"}, 502
    result["error"] = None
    if not result["instances"]:
        result["error"] = f"No instance found for {query!r} (in the projects this credential can see)."
        return result, 404
    return result, 200


def blueprint(backend):
    bp = Blueprint("address", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    def args():
        return request.args.get("q", "").strip(), request.args.get("mode", "address")

    @bp.get("/")
    def index():
        query, mode = args()
        page = {"query": query, "mode": mode, "modes": MODES}
        if not query:
            return render_template("address/index.html", result=None, **page)
        result, status = lookup(backend, query, mode)
        return render_template("address/index.html", result=result, **page), status

    @bp.get("/export.csv")
    def export_csv():
        """The results as CSV (just the header row when nothing matched)."""
        query, mode = args()
        result, status = lookup(backend, query, mode)
        if status not in (200, 404):
            return Response(result["error"] + "\n", status=status, mimetype="text/plain")
        return Response(to_csv(result["instances"]), mimetype="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{csv_filename(query)}"'})

    @bp.get("/api/lookup")
    def api_lookup():
        result, status = lookup(backend, *args())
        return jsonify(result), status

    return bp


def _make_backend(client):
    from .backend import AddressBackend

    return AddressBackend(client)


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="address",
    title="Instance Search",
    nav="Address",
    description="Find the instance behind an IP address or host name, or the instances whose names match "
                "a regular expression: ID, name, owner and project. Every match is listed.",
    needs="Neutron and Nova read access in every project (admin) to search the whole cloud, and Keystone "
          "user and project reads for the owner and project names.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Opening the address lookup…",
)
