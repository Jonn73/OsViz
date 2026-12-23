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

"""Hypervisor usage tool, mounted at ``/usage/``.

Hypervisors grouped by host aggregate with their instances and vCPU use
(oversubscription against Placement shaded red), every hypervisor in one list
with its aggregates and kernel version (over SNMP, with the history of
versions when it has changed; filterable by version and to the hypervisors
running no instances, and exported as CSV), instances not on any
hypervisor, and instances grouped by flavor. Ported from the standalone
``hypervisor_usage.py`` report.

Collecting lists every server in every project, so it runs in the background
and results are cached in a file shared by all workers (see
:mod:`usage_viz.backend`). A page asked for while there is no fresh data
starts a collection and returns a "collecting" page (HTTP 202) that polls
``/usage/collect-status`` and loads the real page when the data is ready.

``OSVIZ_CACHE_MINUTES`` (or the older ``OSVIZ_USAGE_CACHE_MINUTES``)
    How long collected data is reused (default 15; 0 = until refreshed). The
    collection reads the OpenStack data every tool shares
    (:mod:`osviz.shared`), so it also fills the other tools' cache.
``OSVIZ_CACHE_DIR``
    Where the cache file lives (default: systemd ``CacheDirectory``, else
    ``~/.cache/osviz``).
"""

import collections
import csv
import io
import logging
import math
import re
import time

from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, url_for

from osviz.display import cli, csv_cell
from osviz.kernel_history import view as history_view
from osviz.tools import Tool

from . import fmt
from .model import flavor_summary, group_by_flavor

log = logging.getLogger(__name__)


def _stamp(t):
    """A timestamp for a URL, rounded *down* so data collected at t still counts as newer."""
    return f"{math.floor(t * 1000) / 1000:.3f}"


def _row(name, sub, instances, state=None, status=None, warning=None, reason=None):
    """One expandable row of a hypervisor-style list (see usage/_macros.html)."""
    return {"name": name, "sub": sub, "state": state, "status": status, "reason": reason, "instances": instances,
            "vcpus": sum(i.vcpus or 0 for i in instances), "warning": warning}


def hypervisor_rows(agg):
    rows = []
    for hv in agg.hypervisors:
        limit = None
        if hv.vcpu_limit is not None:
            limit = (f"vCPU limit {fmt.limit(hv.vcpu_limit)} "
                     f"({hv.vcpus_physical:,} × {hv.cpu_allocation_ratio:g})")
        kernel = f"kernel {hv.kernel}" if hv.kernel else None
        sub = " · ".join(x for x in (hv.host, hv.hypervisor_type, kernel, limit) if x and x != hv.name)
        warning = None
        if hv.over_vcpu_limit:
            warning = f"Oversubscribed: {hv.vcpus_used:,} vCPUs allocated, limit {fmt.limit(hv.vcpu_limit)}"
        rows.append(_row(hv.name, sub, hv.instances, hv.state or "?", hv.status or "?", warning,
                         hv.disabled_reason))
    return rows


def hypervisor_context(snap, slug):
    """Template variables for one hypervisor's page or floating panel (404 if unknown)."""
    hv = snap.hypervisor_by_slug(slug)
    if hv is None:
        abort(404)
    return {
        "hv": hv,
        "flavors": flavor_summary(hv.instances),
        "member_of": snap.aggregates_of(hv),
        "kernel_history": history_view(hv.kernel_history),
        "ram_total": sum(i.ram_mb or 0 for i in hv.instances),
        "disk_total": sum(i.disk_gb or 0 for i in hv.instances),
        # The openstack commands that show the same, with copy buttons in the panel.
        "cli": [c for c in (cli("hypervisor", "show", hv.name),
                            cli("server", "list", "--all-projects", "--host", hv.host, "--long")) if c],
    }


NO_KERNEL = "-"  # the kernel filter's value for hypervisors with no version reported


def all_hypervisor_rows(snap, kernel_filter="", empty_only=False):
    """One row per hypervisor for the "All hypervisors" view, by name.

    Optionally only those of one kernel version, or (``empty_only``) those running no instances.
    """
    rows = []
    for hv in sorted(snap.hypervisors, key=lambda h: h.name.lower()):
        if empty_only and hv.instances:
            continue
        if kernel_filter == NO_KERNEL and hv.kernel:
            continue
        if kernel_filter not in ("", NO_KERNEL) and hv.kernel != kernel_filter:
            continue
        member_of = snap.aggregates_of(hv)
        rows.append({
            "hv": hv,
            "slug": snap.hypervisor_slug(hv.name),
            "aggregates": [a for a in member_of if not a.synthetic],
            "unassigned": next((a for a in member_of if a.synthetic), None),
            "history": history_view(hv.kernel_history),
        })
    return rows


def _number(value):
    """A number for CSV: no thousands separators, an integer when whole."""
    if value is None:
        return None
    return int(value) if value == int(value) else round(value, 1)


# The "All hypervisors" CSV export: (header, value of a row).
CSV_COLUMNS = [
    ("hypervisor", lambda r: r["hv"].name),
    ("host", lambda r: r["hv"].host),
    ("type", lambda r: r["hv"].hypervisor_type),
    ("host_ip", lambda r: r["hv"].host_ip),
    ("state", lambda r: r["hv"].state),
    ("status", lambda r: r["hv"].status),
    ("disabled_reason", lambda r: r["hv"].disabled_reason),
    ("aggregates", lambda r: "; ".join(a.name for a in r["aggregates"])),
    ("instances", lambda r: len(r["hv"].instances)),
    ("vcpus_used", lambda r: r["hv"].vcpus_used),
    ("vcpu_limit", lambda r: _number(r["hv"].vcpu_limit)),
    ("kernel", lambda r: r["hv"].kernel),
    ("kernel_changed", lambda r: "yes" if r["hv"].kernel_changed else "no"),
    ("sys_descr", lambda r: r["hv"].sys_descr),
]


def hypervisors_csv(rows):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([name for name, _value in CSV_COLUMNS])
    for r in rows:
        writer.writerow([csv_cell(value(r)) for _name, value in CSV_COLUMNS])
    return out.getvalue()


def blueprint(backend):
    bp = Blueprint("usage", __name__, template_folder="templates",
                   static_folder="static", static_url_path="/static")

    @bp.context_processor
    def helpers():
        return {"fmt": fmt, "now": time.time()}

    def safe_next(target):
        """Only ever send the browser back to a page of this tool."""
        home = url_for("usage.index")
        return target if target and target.startswith(home) and "//" not in target else home

    def collecting_page(next_url, since, asked, state):
        status_url = url_for("usage.collect_status", since=_stamp(since), asked=_stamp(asked))
        return render_template("usage/collecting.html", snap=None, next_url=next_url,
                               status_url=status_url, state=state), 202

    def load():
        """Return (snapshot, None), or (None, response) while collecting or after an error."""
        try:
            snap = backend.cached()
            if snap:
                return snap, None
            asked = time.time()
            state = backend.start(since=0.0, asked=asked)
            if state["state"] == "ready":
                snap = backend.cached()
                if snap:
                    return snap, None
            return None, collecting_page(request.path, 0.0, asked, state)
        except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure to the user
            log.exception("Usage collection failed")
            backend.reset()
            return None, (render_template("usage/error.html", error=f"OpenStack query failed: {exc}"), 502)

    @bp.get("/")
    def index():
        snap, error = load()
        if error:
            return error
        hvs = snap.hypervisors
        return render_template(
            "usage/index.html", snap=snap,
            real_aggregates=[a for a in snap.aggregates if not a.synthetic],
            instance_total=sum(len(h.instances) for h in hvs),
            vcpu_total=sum(h.vcpus_used for h in hvs),
            unplaced_vcpus=sum(i.vcpus or 0 for i in snap.unplaced),
        )

    @bp.get("/aggregates/<slug>")
    def aggregate(slug):
        snap, error = load()
        if error:
            return error
        agg = snap.aggregate(slug)
        if agg is None:
            abort(404)
        return render_template("usage/aggregate.html", snap=snap, agg=agg, rows=hypervisor_rows(agg),
                               any_limits=any(h.vcpu_limit is not None for h in agg.hypervisors))

    def hypervisor_filters(snap):
        """The "All hypervisors" filters from the query string: (kernel version, empty only)."""
        kernel_filter = request.args.get("kernel", "").strip()
        if kernel_filter not in {"", NO_KERNEL, *(v for v, _ in snap.kernel_versions())}:
            kernel_filter = ""  # a version no hypervisor reports any more: show them all
        return kernel_filter, request.args.get("empty") == "1"

    @bp.get("/hypervisors")
    def hypervisors():
        snap, error = load()
        if error:
            return error
        versions = snap.kernel_versions()
        kernel_filter, empty_only = hypervisor_filters(snap)
        rows = all_hypervisor_rows(snap, kernel_filter, empty_only)
        return render_template(
            "usage/hypervisors.html", snap=snap, rows=rows, versions=versions, kernel_filter=kernel_filter,
            empty_only=empty_only, empty_count=sum(1 for h in snap.hypervisors if not h.instances),
            no_kernel=NO_KERNEL, no_kernel_count=sum(1 for h in snap.hypervisors if not h.kernel),
            changed=sum(1 for r in rows if r["hv"].kernel_changed),
            instance_total=sum(len(r["hv"].instances) for r in rows),
            vcpu_total=sum(r["hv"].vcpus_used for r in rows),
            any_limits=any(r["hv"].vcpu_limit is not None for r in rows))

    @bp.get("/hypervisors.csv")
    def hypervisors_export():
        """The "All hypervisors" rows, with the same filters, as CSV."""
        snap, error = load()
        if error:
            return error
        kernel_filter, empty_only = hypervisor_filters(snap)
        kernel = "none" if kernel_filter == NO_KERNEL else re.sub(r"[^A-Za-z0-9._-]+", "_", kernel_filter)[:60]
        name = "hypervisors" + ("-empty" if empty_only else "") + (f"-kernel-{kernel}" if kernel_filter else "")
        return Response(hypervisors_csv(all_hypervisor_rows(snap, kernel_filter, empty_only)),
                        mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    @bp.get("/unplaced")
    def unplaced():
        snap, error = load()
        if error:
            return error
        by_status = collections.defaultdict(list)
        for i in snap.unplaced:
            by_status[i.status].append(i)
        return render_template("usage/unplaced.html", snap=snap,
                               rows=[_row(s, "", by_status[s]) for s in sorted(by_status)])

    @bp.get("/flavors")
    def flavors():
        snap, error = load()
        if error:
            return error
        return render_template("usage/flavors.html", snap=snap, types=group_by_flavor(snap))

    @bp.get("/flavors/<slug>")
    def flavor_type(slug):
        snap, error = load()
        if error:
            return error
        ftype = next((t for t in group_by_flavor(snap) if t.slug == slug), None)
        if ftype is None:
            abort(404)
        return render_template("usage/flavor_type.html", snap=snap, ftype=ftype,
                               statuses=sorted({i.status for i, _ in ftype.instances}),
                               projects=len({i.project_id for i, _ in ftype.instances}))

    @bp.get("/hypervisors/<slug>")
    def hypervisor(slug):
        snap, error = load()
        if error:
            return error
        return render_template("usage/hypervisor.html", snap=snap, **hypervisor_context(snap, slug))

    @bp.get("/hypervisors/<slug>/panel")
    def hypervisor_panel(slug):
        """HTML fragment for the floating hypervisor panel. Never waits for a collection."""
        try:
            snap = backend.cached()
            if snap is None:
                backend.start(since=0.0, asked=time.time())
                return render_template("usage/panel_message.html",
                                       message="The usage data has expired and is being collected "
                                               "again. Close this and reload the page in a moment."), 202
        except Exception as exc:  # noqa: BLE001
            log.exception("Usage panel failed")
            backend.reset()
            return render_template("usage/panel_message.html", message=f"OpenStack query failed: {exc}"), 502
        return render_template("usage/hypervisor_panel.html", snap=snap, **hypervisor_context(snap, slug))

    @bp.post("/refresh")
    def refresh():
        """Start a new collection; the collecting page waits for data newer than now."""
        asked = time.time()
        backend.start(since=asked, asked=asked)
        return redirect(url_for("usage.collecting", next=safe_next(request.form.get("next")),
                                since=_stamp(asked), asked=_stamp(asked)), code=303)

    def _times():
        try:
            return float(request.args.get("since", 0)), float(request.args.get("asked", 0))
        except ValueError:
            abort(400)

    @bp.get("/collecting")
    def collecting():
        since, asked = _times()
        next_url = safe_next(request.args.get("next"))
        state = backend.status(since, asked)
        if state["state"] == "ready":
            return redirect(next_url, code=303)
        return collecting_page(next_url, since, asked, state)

    @bp.get("/collect-status")
    def collect_status():
        """Polled by the collecting page; also restarts a collection if none is running
        (e.g. the worker that was collecting was restarted)."""
        since, asked = _times()
        try:
            state = backend.start(since=since, asked=asked)
        except Exception as exc:  # noqa: BLE001
            log.exception("Usage status check failed")
            state = {"state": "error", "error": f"OpenStack query failed: {exc}"}
        return jsonify(state), 200, {"Cache-Control": "no-store"}

    return bp


def _make_backend(client):
    from osviz.shared import ttl_minutes

    from .backend import UsageBackend

    return UsageBackend(client, ttl_minutes=ttl_minutes())


def _make_mock():
    from .mock import MockBackend

    return MockBackend()


TOOL = Tool(
    slug="usage",
    title="Hypervisor usage",
    nav="Usage",
    description="Instances and vCPUs per hypervisor, grouped by aggregate, with oversubscription "
                "against Placement highlighted; every hypervisor with its aggregates and kernel version; "
                "instances not on any hypervisor; and instances by flavor.",
    needs="Admin: every server in every project, hypervisors, aggregates, Keystone projects and "
          "Placement inventories.",
    make_backend=_make_backend,
    make_mock=_make_mock,
    blueprint=blueprint,
    loading="Loading hypervisor usage…",
)
