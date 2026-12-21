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

"""Instance search tool, mounted at ``/address/``.

Enter an IP address or host name and get the Nova instance(s) it belongs to:
instance ID (linked to the instance tool when that is enabled), name, owner
(the user who created it) and project. Addresses are matched through Neutron
ports (fixed and floating IPs); a host name is resolved through DNS and also
matched against instance names. The ``regex`` mode instead matches instance
names against a regular expression. Every match is listed when there are several.
``deleted=1`` (**Include deleted**) also searches deleted instances that Nova
still keeps (see :mod:`.backend`).
Uses the suite's shared OpenStack connection (see :mod:`osviz` for
configuration).

Each search's result is cached for a few minutes (see :mod:`.cache`), so
**Export to CSV** downloads what the page showed without searching again.

Configuration (environment variables):

``OSVIZ_SEARCH_CACHE_MINUTES``
    How long a search result is kept for the CSV export (default 10; 0
    turns the cache off, so every export searches again).
``OSVIZ_CACHE_DIR``
    The suite's cache directory (see :mod:`usage_viz`); results go in its
    ``instance-search/`` subdirectory, shared by all workers.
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
               ("deleted_at", "deleted_at"), ("baremetal_node", "baremetal_node"), ("addresses", "addresses"),
               ("matched_by", "matched_by"))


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


def lookup(backend, query, mode="address", deleted=False):
    """Return ``(result, status)``.

    ``result`` is the backend's output plus ``error``. Status is 400 for
    invalid input, 404 when nothing matched, 502 when OpenStack failed (the
    connection is then reset), else 200, however many instances matched.
    """
    empty = {"query": query, "kind": None, "addresses": [], "instances": [], "notes": [], "dns_error": None}
    try:
        result = backend.find(query, mode, deleted=deleted)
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


def make_cache(backend):
    """The result cache for this backend's cloud and region, configured from the environment."""
    from usage_viz.backend import default_cache_dir

    from .cache import ResultCache, cache_minutes

    client = getattr(backend, "client", None)
    scope = "|".join(str(p) for p in client.describe()) if client is not None else "demo"
    return ResultCache(default_cache_dir(), cache_minutes() * 60, scope)


def blueprint(backend, cache=None):
    bp = Blueprint("address", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")
    cache = make_cache(backend) if cache is None else cache

    def search(query, mode, deleted):
        """A fresh lookup, cached (when it worked) for the CSV export."""
        result, status = lookup(backend, query, mode, deleted)
        if status in (200, 404):
            cache.put(mode, query, {"result": result, "status": status}, deleted=deleted)
        return result, status

    def args():
        return (request.args.get("q", "").strip(), request.args.get("mode", "address"),
                request.args.get("deleted") in ("1", "on", "true"))

    @bp.get("/")
    def index():
        query, mode, deleted = args()
        page = {"query": query, "mode": mode, "modes": MODES, "deleted": deleted}
        if not query:
            return render_template("address/index.html", result=None, **page)
        result, status = search(query, mode, deleted)
        return render_template("address/index.html", result=result, **page), status

    @bp.get("/export.csv")
    def export_csv():
        """The results as CSV (just the header row when nothing matched).

        Uses the result the page just showed when it is still cached, else searches again.
        """
        query, mode, deleted = args()
        cached = cache.get(mode, query, deleted=deleted)
        result, status = (cached["result"], cached["status"]) if cached else search(query, mode, deleted)
        if status not in (200, 404):
            return Response(result["error"] + "\n", status=status, mimetype="text/plain")
        return Response(to_csv(result["instances"]), mimetype="text/csv", headers={
            "Content-Disposition": f'attachment; filename="{csv_filename(query)}"'})

    @bp.get("/api/lookup")
    def api_lookup():
        query, mode, deleted = args()
        result, status = search(query, mode, deleted)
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
                "a regular expression: ID, name, owner and project. Every match is listed, deleted "
                "instances too if you ask.",
    needs="Neutron and Nova read access in every project (admin) to search the whole cloud, and Keystone "
          "user and project reads for the owner and project names. Including deleted instances needs admin.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Opening the address lookup…",
)
