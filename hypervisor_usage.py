#!/usr/bin/env python3
"""Report hypervisor usage, grouped by host aggregate, as static HTML pages.

Writes an index page listing every aggregate, plus one page per aggregate that
lists its hypervisors with instance and vCPU counts. Each hypervisor expands to
show the instances on it, their flavor, vCPUs, RAM, disk and owning project.
The hypervisor list can be sorted by name, instance count or vCPUs used by
clicking the column headings. A separate page lists the instances that are not
on any hypervisor, grouped by instance state.

A second report, starting at flavors.html, groups flavors by type (flavor names
are <type>.<size>) with the sizes in vCPU order, and has one page per type.
Each size on it expands to list its instances with their hypervisor, state,
launch time and project. The instance tables sort on any column and filter by
state.

Hypervisors whose allocated vCPUs exceed their limit in Placement, (physical
vCPUs - reserved) x cpu_allocation_ratio, are shaded red on the aggregate pages.

Needs admin credentials: it lists servers across all projects, hypervisors,
aggregates, Keystone projects and Placement inventories.

Usage:
    hypervisor_usage.py --os-cloud mycloud --output-dir report/
    hypervisor_usage.py --os-cloud mycloud --s3-url s3://bucket/reports/hypervisors

With --s3-url the pages are also uploaded to S3 (needs boto3, which uses the
standard AWS credential chain: AWS_* env vars, ~/.aws, AWS_PROFILE). Use
--s3-endpoint-url for S3-compatible storage such as Ceph RGW. Add
--s3-delete-stale to remove aggregate pages left over from earlier runs.

OpenStack query results are cached in a JSON file (by default one per cloud and
region under ~/.cache/hypervisor_usage/) and reused for 15 minutes, or for
--cache-timeout minutes; 0 means the cache never expires. --refresh ignores
the cache and queries OpenStack again.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import datetime
import html
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse

import openstack
import openstack.config
import openstack.connection
from openstack import exceptions

NO_AGGREGATE = "(no aggregate)"
UNPLACED_PAGE = "unplaced.html"
FLAVOR_INDEX_PAGE = "flavors.html"
NO_TYPE = "(no type)"  # flavors whose name has no "<type>." prefix
# Pages that change name between runs as aggregates and flavors come and go;
# the only objects --s3-delete-stale will ever remove.
NUMBERED_PAGE_RE = re.compile(r"(aggregate|flavor)-\d{3}-[a-z0-9-]+\.html")
CACHE_VERSION = 3  # bump when the cached data's shape changes
DEFAULT_CACHE_TIMEOUT = 15  # minutes
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8"}


@dataclasses.dataclass
class Instance:
    id: str
    name: str
    status: str
    flavor_name: str
    vcpus: int | None
    ram_mb: int | None
    disk_gb: int | None
    project_id: str
    project_name: str
    launched_at: str | None  # ISO 8601 UTC from Nova; None if never launched


@dataclasses.dataclass
class Hypervisor:
    name: str
    host: str | None
    hypervisor_type: str | None
    state: str | None
    status: str | None
    instances: list[Instance] = dataclasses.field(default_factory=list)
    # From the Placement VCPU inventory; None if unavailable (e.g. Ironic).
    vcpus_physical: int | None = None  # total - reserved
    cpu_allocation_ratio: float | None = None

    @property
    def vcpus_used(self) -> int:
        return sum(i.vcpus or 0 for i in self.instances)

    @property
    def vcpu_limit(self) -> float | None:
        if self.vcpus_physical is None or self.cpu_allocation_ratio is None:
            return None
        return self.vcpus_physical * self.cpu_allocation_ratio

    @property
    def over_vcpu_limit(self) -> bool:
        limit = self.vcpu_limit
        return limit is not None and self.vcpus_used > limit


@dataclasses.dataclass
class Aggregate:
    name: str
    availability_zone: str | None
    hypervisors: list[Hypervisor]

    @property
    def instance_count(self) -> int:
        return sum(len(h.instances) for h in self.hypervisors)

    @property
    def vcpus_used(self) -> int:
        return sum(h.vcpus_used for h in self.hypervisors)


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr)


def _attr(obj, key):
    """Read a field from either an SDK resource or a plain dict."""
    if obj is None:
        return None
    if isinstance(obj, dict) and not hasattr(obj, "_body"):
        return obj.get(key)
    return getattr(obj, key, None)


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------


def load_project_names(conn) -> dict[str, str]:
    try:
        return {p.id: p.name for p in conn.identity.projects()}
    except exceptions.SDKException as e:
        warn(f"could not list projects, project names will be blank: {e}")
        return {}


def flavor_details(conn, server_flavor, cache: dict):
    """Return (name, vcpus, ram_mb, disk_gb) for a server's flavor.

    Compute API >= 2.47 embeds the flavor in the server record. Older clouds
    only return a flavor ID, which is looked up (and may have been deleted).
    """
    # Only embedded flavors carry original_name. Don't test id (the SDK copies
    # original_name into it) or vcpus (it defaults missing numbers to 0).
    original_name = _attr(server_flavor, "original_name")
    if original_name:
        return (
            original_name,
            _attr(server_flavor, "vcpus"),
            _attr(server_flavor, "ram"),
            _attr(server_flavor, "disk"),
        )

    flavor_id = _attr(server_flavor, "id")
    if not flavor_id:
        return ("unknown", None, None, None)
    if flavor_id not in cache:
        try:
            cache[flavor_id] = conn.compute.get_flavor(flavor_id)
        except exceptions.ResourceNotFound:
            cache[flavor_id] = None
    flavor = cache[flavor_id]
    if flavor is None:
        return (f"{flavor_id} (deleted)", None, None, None)
    return (flavor.name, flavor.vcpus, flavor.ram, flavor.disk)


def load_vcpu_inventory(conn, hypervisors: list[tuple[str, Hypervisor]]) -> None:
    """Set each hypervisor's physical vCPUs and allocation ratio from Placement.

    hypervisors is [(hypervisor id, Hypervisor)]. Nova names each compute
    node's resource provider after the hypervisor and gives it the same UUID.
    Failures only lose the oversubscription highlighting.
    """
    try:
        providers = list(conn.placement.resource_providers())
    except exceptions.SDKException as e:
        warn(f"could not list Placement resource providers; vCPU limits won't be shown: {e}")
        return
    by_id = {rp.id: rp for rp in providers}
    by_name = {rp.name: rp for rp in providers}
    for hv_id, hv in hypervisors:
        rp = by_id.get(hv_id) or by_name.get(hv.name)
        if rp is None:
            warn(f"no Placement resource provider for hypervisor {hv.name!r}")
            continue
        try:
            inventory = conn.placement.get_resource_provider_inventory("VCPU", resource_provider=rp.id)
        except exceptions.ResourceNotFound:
            continue  # no VCPU inventory, e.g. an Ironic node
        except exceptions.SDKException as e:
            warn(f"could not read the VCPU inventory of {hv.name!r}: {e}")
            continue
        hv.vcpus_physical = (inventory.total or 0) - (inventory.reserved or 0)
        hv.cpu_allocation_ratio = inventory.allocation_ratio


def collect(conn) -> tuple[list[Aggregate], list[Instance]]:
    """Gather hypervisors, their instances and aggregates.

    Returns the aggregates sorted by name (hypervisors not in any aggregate are
    put in a trailing NO_AGGREGATE group) and the instances that could not be
    matched to a hypervisor (e.g. never scheduled or shelved-offloaded).
    """
    projects = load_project_names(conn)

    hypervisors: dict[str, Hypervisor] = {}
    by_host: dict[str, list[Hypervisor]] = collections.defaultdict(list)
    with_ids: list[tuple[str, Hypervisor]] = []
    for h in conn.compute.hypervisors(details=True):
        host = (h.service_details or {}).get("host")
        hv = Hypervisor(
            name=h.name,
            host=host,
            hypervisor_type=h.hypervisor_type,
            state=h.state,
            status=h.status,
        )
        hypervisors[hv.name] = hv
        with_ids.append((h.id, hv))
        if host:
            by_host[host].append(hv)
    load_vcpu_inventory(conn, with_ids)

    flavor_cache: dict = {}
    unplaced: list[Instance] = []
    for s in conn.compute.servers(details=True, all_projects=True):
        flavor_name, vcpus, ram, disk = flavor_details(conn, s.flavor, flavor_cache)
        instance = Instance(
            id=s.id,
            name=s.name or "",
            status=s.status or "UNKNOWN",
            flavor_name=flavor_name,
            vcpus=vcpus,
            ram_mb=ram,
            disk_gb=disk,
            project_id=s.project_id or "",
            project_name=projects.get(s.project_id, ""),
            launched_at=s.launched_at,
        )
        hv = hypervisors.get(s.hypervisor_hostname)
        if hv is None and len(by_host.get(s.compute_host, [])) == 1:
            hv = by_host[s.compute_host][0]
        if hv is None:
            unplaced.append(instance)
        else:
            hv.instances.append(instance)

    def by_name(i):
        return (i.name.lower(), i.id)

    for hv in hypervisors.values():
        hv.instances.sort(key=by_name)
    unplaced.sort(key=by_name)

    aggregates = []
    in_aggregate = set()
    for agg in conn.compute.aggregates():
        members = []
        for host in agg.hosts or []:
            if host not in by_host:
                warn(f"aggregate {agg.name!r} lists host {host!r} with no hypervisor")
            members.extend(by_host.get(host, []))
        in_aggregate.update(hv.name for hv in members)
        members.sort(key=lambda hv: hv.name.lower())
        aggregates.append(Aggregate(agg.name, agg.availability_zone, members))
    aggregates.sort(key=lambda a: a.name.lower())

    leftover = sorted(
        (hv for hv in hypervisors.values() if hv.name not in in_aggregate),
        key=lambda hv: hv.name.lower(),
    )
    if leftover:
        aggregates.append(Aggregate(NO_AGGREGATE, None, leftover))

    return aggregates, unplaced


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


def default_cache_file(cloud: str, region: str | None) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    name = slugify(f"{cloud}-{region}" if region else cloud)
    return os.path.join(base, "hypervisor_usage", f"{name}.json")


def save_cache(path, aggregates, unplaced, cloud, region, collected_at: float) -> None:
    """Write the collected data to path atomically, readable only by the owner."""
    # A hypervisor can be in several aggregates: store it once, refer by name.
    hypervisors = {hv.name: hv for agg in aggregates for hv in agg.hypervisors}
    data = {
        "version": CACHE_VERSION,
        "cloud": cloud,
        "region": region,
        "collected_at": collected_at,
        "hypervisors": [dataclasses.asdict(hv) for hv in hypervisors.values()],
        "aggregates": [
            {
                "name": agg.name,
                "availability_zone": agg.availability_zone,
                "hypervisors": [hv.name for hv in agg.hypervisors],
            }
            for agg in aggregates
        ],
        "unplaced": [dataclasses.asdict(i) for i in unplaced],
    }
    directory = os.path.dirname(os.path.abspath(path))
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".cache-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
    except OSError as e:
        warn(f"could not write cache {path}: {e}")


def fmt_age(seconds: float) -> str:
    minutes = max(seconds, 0) / 60
    if minutes < 120:
        return f"{minutes:.0f} min"
    if minutes < 48 * 60:
        return f"{minutes / 60:.0f} hours"
    return f"{minutes / 1440:.0f} days"


def load_cache(path, cloud, region, timeout_minutes: float):
    """Return (aggregates, unplaced, collected_at) from path, or None.

    None means there is no usable cache: missing, expired, for another cloud
    or region, or unreadable. timeout_minutes == 0 means it never expires.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        warn(f"ignoring unreadable cache {path}: {e}")
        return None

    try:
        if data["version"] != CACHE_VERSION:
            print(f"cache {path} is from another version of this script, ignoring it")
            return None
        if (data["cloud"], data["region"]) != (cloud, region):
            print(f"cache {path} is for cloud {data['cloud']!r} region {data['region']!r}, ignoring it")
            return None
        collected_at = float(data["collected_at"])
        age = time.time() - collected_at
        if timeout_minutes and age > timeout_minutes * 60:
            print(f"cache {path} expired ({fmt_age(age)} old), querying OpenStack")
            return None

        hypervisors = {}
        for h in data["hypervisors"]:
            instances = [Instance(**i) for i in h.pop("instances")]
            hypervisors[h["name"]] = Hypervisor(**h, instances=instances)
        aggregates = [
            Aggregate(a["name"], a["availability_zone"], [hypervisors[n] for n in a["hypervisors"]])
            for a in data["aggregates"]
        ]
        unplaced = [Instance(**i) for i in data["unplaced"]]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        warn(f"ignoring malformed cache {path}: {e!r}")
        return None

    print(f"using cached OpenStack data from {path} ({fmt_age(age)} old)")
    return aggregates, unplaced, collected_at


# ---------------------------------------------------------------------------
# HTML output
# ---------------------------------------------------------------------------

CSS = """\
:root {
  --bg: #f7f7f5; --surface: #ffffff; --text: #1d1d1b; --muted: #6b6b66;
  --border: #e2e1dc; --accent: #2f5fa7; --row-hover: #f0efea;
  --ok: #2e7d4f; --bad: #b3261e;
  --over-bg: #fde3e1; --over-bg-hover: #fad3cf;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #161615; --surface: #1f1f1d; --text: #ecebe6; --muted: #9a9993;
    --border: #34332f; --accent: #8db4f0; --row-hover: #2a2926;
    --ok: #6fc794; --bad: #f2867e;
    --over-bg: #4a2321; --over-bg-hover: #5a2a27;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
}
main { max-width: 1200px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 1.6rem; margin: 0 0 4px; }
a { color: var(--accent); }
.meta { color: var(--muted); font-size: 0.85rem; margin: 0 0 20px; }
.stats { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
.stat {
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 10px 16px; min-width: 130px;
}
.stat b { display: block; font-size: 1.4rem; font-variant-numeric: tabular-nums; }
.stat span { color: var(--muted); font-size: 0.8rem; }
.toolbar { display: flex; gap: 8px; margin-bottom: 10px; }
button {
  font: inherit; font-size: 0.85rem; padding: 4px 12px; cursor: pointer;
  background: var(--surface); color: var(--text);
  border: 1px solid var(--border); border-radius: 6px;
}
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; background: var(--surface); }
th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; }
th { font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); font-weight: 600; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.id { color: var(--muted); font-family: ui-monospace, monospace; font-size: 0.8rem; }
.list { border: 1px solid var(--border); border-radius: 8px; overflow: hidden; background: var(--surface); }
.hv-row {
  display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 1.4fr) 90px 90px;
  gap: 12px; align-items: center; padding: 9px 14px;
}
.list-head { font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); font-weight: 600; border-bottom: 1px solid var(--border); }
.hv-row.cols3 { grid-template-columns: minmax(0, 3fr) 90px 90px; }
.hv-row .num { text-align: right; font-variant-numeric: tabular-nums; }
.sort {
  all: unset; cursor: pointer; font: inherit; color: inherit;
  text-transform: inherit; letter-spacing: inherit;
}
.sort:hover, [aria-sort="ascending"] .sort, [aria-sort="descending"] .sort { color: var(--text); }
.sort:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 3px; }
.sort::after { content: ""; display: inline-block; width: 1.2em; text-align: right; }
[aria-sort="ascending"] .sort::after { content: "\\25B2"; }
[aria-sort="descending"] .sort::after { content: "\\25BC"; }
details + details, .list-head + details { border-top: 1px solid var(--border); }
summary { list-style: none; cursor: pointer; }
summary::-webkit-details-marker { display: none; }
summary:hover { background: var(--row-hover); }
details.over > summary { background: var(--over-bg); }
details.over > summary:hover { background: var(--over-bg-hover); }
.legend { display: inline-block; width: 0.9em; height: 0.9em; vertical-align: -0.1em; margin-right: 4px;
  background: var(--over-bg); border: 1px solid var(--bad); border-radius: 2px; }
summary .name::before {
  content: "\\25B8"; display: inline-block; width: 1.1em; color: var(--muted);
  transition: transform 0.15s;
}
details[open] summary .name::before { transform: rotate(90deg); }
.name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sub { color: var(--muted); font-size: 0.8rem; font-weight: 400; margin-left: 1.1em; }
.state { font-size: 0.85rem; }
.up { color: var(--ok); }
.down { color: var(--bad); }
.instances { padding: 4px 14px 14px; background: var(--bg); }
.instances table { border: 1px solid var(--border); font-size: 0.875rem; }
.empty { color: var(--muted); padding: 8px 0 0; margin: 0; }
tbody.type th { background: var(--bg); color: var(--text); font-size: 0.85rem; text-transform: none; letter-spacing: 0; }
tbody.type td.size { padding-left: 24px; }
.toolbar label { color: var(--muted); font-size: 0.85rem; margin-left: auto; align-self: center; }
.toolbar select.state-filter { font-size: 0.85rem; }
th .sort { text-transform: uppercase; }
select.state-filter {
  font: inherit; font-size: 0.8rem; text-transform: none; letter-spacing: 0; margin-left: 6px;
  padding: 1px 4px; color: var(--text); background: var(--surface);
  border: 1px solid var(--border); border-radius: 4px;
}
@media (max-width: 640px) {
  .hv-row, .hv-row.cols3 { grid-template-columns: minmax(0, 1fr) 70px 70px; }
  .hv-row .state { display: none; }
}
"""

LIST_JS = """\
function setAll(open) {
  document.querySelectorAll("details.hv").forEach(function (d) { d.open = open; });
}

// Clicking a heading sorts by that column; clicking it again reverses the
// order. Numeric columns start descending (busiest first), names ascending.
function sortList(button) {
  var head = button.closest(".list-head");
  var list = head.parentElement;
  var key = button.dataset.key;
  var dir;
  if (head.dataset.sortKey === key) {
    dir = head.dataset.sortDir === "asc" ? "desc" : "asc";
  } else {
    dir = key === "name" ? "asc" : "desc";
  }
  head.dataset.sortKey = key;
  head.dataset.sortDir = dir;
  head.querySelectorAll("[aria-sort]").forEach(function (h) {
    h.setAttribute("aria-sort", "none");
  });
  button.parentElement.setAttribute("aria-sort", dir === "asc" ? "ascending" : "descending");

  var sign = dir === "asc" ? 1 : -1;
  var items = Array.from(list.querySelectorAll(":scope > details"));
  items.sort(function (a, b) {
    var byName = a.dataset.name.localeCompare(b.dataset.name, undefined, { numeric: true });
    if (key === "name") return sign * byName;
    return sign * (Number(a.dataset[key]) - Number(b.dataset[key])) || byName;
  });
  items.forEach(function (d) { list.appendChild(d); });
}
"""


TABLE_JS = """\
// Click a heading to sort that table by the column; click again to reverse.
// Cells sort on their data-sort value; blank values always go last.
function sortTable(button) {
  var th = button.closest("th");
  var tbody = th.closest("table").tBodies[0];
  var col = Array.prototype.indexOf.call(th.parentElement.children, th);
  var dir = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
  th.parentElement.querySelectorAll("th").forEach(function (h) {
    h.setAttribute("aria-sort", "none");
  });
  th.setAttribute("aria-sort", dir);
  var sign = dir === "ascending" ? 1 : -1;
  var rows = Array.from(tbody.rows);
  rows.sort(function (a, b) {
    var x = a.cells[col].dataset.sort, y = b.cells[col].dataset.sort;
    if (x === y) return 0;  // stable sort keeps the previous order for ties
    if (!x) return 1;
    if (!y) return -1;
    return sign * x.localeCompare(y, undefined, { numeric: true });
  });
  rows.forEach(function (r) { tbody.appendChild(r); });
}

// The state filter applies to every table on the page.
function filterState(value) {
  document.querySelectorAll("select.state-filter").forEach(function (s) { s.value = value; });
  document.querySelectorAll("table.filterable").forEach(function (table) {
    var rows = Array.from(table.tBodies[0].rows);
    var shown = 0;
    rows.forEach(function (r) {
      var match = !value || r.dataset.status === value;
      r.hidden = !match;
      if (match) shown++;
    });
    var size = table.closest("details");
    size.querySelector(".shown").textContent =
      value ? " · " + shown + " of " + rows.length + " shown" : "";
    table.closest(".scroll").hidden = shown === 0;
  });
}

function setAll(open) {
  document.querySelectorAll("details.flavor").forEach(function (d) { d.open = open; });
}

// Open the size a link points at (flavors.html links to page#size-N).
function openLinked() {
  var target = location.hash && document.getElementById(location.hash.slice(1));
  if (target && target.tagName === "DETAILS") {
    target.open = true;
    target.scrollIntoView();
  }
}
window.addEventListener("hashchange", openLinked);
document.addEventListener("DOMContentLoaded", openLinked);
"""


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def fmt_num(value) -> str:
    return "&ndash;" if value is None else f"{value:,}"


def fmt_ram(mb) -> str:
    if mb is None:
        return "&ndash;"
    if mb >= 1024 and mb % 1024 == 0:
        return f"{mb // 1024:,} GiB"
    return f"{mb:,} MiB"


def fmt_disk(gb) -> str:
    return "&ndash;" if gb is None else f"{gb:,} GB"


def fmt_limit(value: float) -> str:
    return f"{value:,.0f}" if value == int(value) else f"{value:,.1f}"


def fmt_launched(value: str | None) -> str:
    """Nova's launched_at ("2024-05-01T12:34:56.000000", UTC) as "2024-05-01 12:34 UTC"."""
    if not value:
        return "&ndash;"
    try:
        when = datetime.datetime.fromisoformat(value)
    except ValueError:
        return esc(value)
    return esc(when.strftime("%Y-%m-%d %H:%M") + " UTC")


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "aggregate"


def page(title: str, body: str, script: str = "") -> str:
    script_tag = f"<script>\n{script}</script>\n" if script else ""
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)}</title>\n"
        '<link rel="stylesheet" href="style.css">\n'
        f"{script_tag}</head>\n<body>\n<main>\n{body}</main>\n</body>\n</html>\n"
    )


def stat(value, label: str) -> str:
    return f'<div class="stat"><b>{fmt_num(value)}</b><span>{esc(label)}</span></div>'


def render_index(aggregates, filenames, unplaced, meta) -> str:
    unplaced_vcpus = sum(i.vcpus or 0 for i in unplaced)
    hv_names = {hv.name for a in aggregates for hv in a.hypervisors}
    hvs = {hv.name: hv for a in aggregates for hv in a.hypervisors}.values()
    rows = []
    for agg, filename in zip(aggregates, filenames):
        rows.append(
            "<tr>"
            f'<td><a href="{esc(filename)}">{esc(agg.name)}</a></td>'
            f"<td>{esc(agg.availability_zone or '')}</td>"
            f'<td class="num">{fmt_num(len(agg.hypervisors))}</td>'
            f'<td class="num">{fmt_num(agg.instance_count)}</td>'
            f'<td class="num">{fmt_num(agg.vcpus_used)}</td>'
            "</tr>"
        )
    unplaced_note = (
        f'<p class="meta"><a href="{UNPLACED_PAGE}">{len(unplaced):,} instance(s)</a> '
        f"({unplaced_vcpus:,} vCPUs) are not on any hypervisor, e.g. unscheduled or "
        "shelved-offloaded, and are not included in the totals above.</p>\n"
        if unplaced
        else '<p class="meta">Every instance is on a hypervisor.</p>\n'
    )
    body = (
        "<h1>Hypervisor usage</h1>\n"
        f'<p class="meta">{meta}</p>\n'
        f'<p><a href="{FLAVOR_INDEX_PAGE}">Instances by flavor &rarr;</a></p>\n'
        '<div class="stats">'
        + stat(len(aggregates), "aggregates")
        + stat(len(hv_names), "hypervisors")
        + stat(sum(len(h.instances) for h in hvs), "instances")
        + stat(sum(h.vcpus_used for h in hvs), "vCPUs used")
        + "</div>\n"
        '<div class="scroll"><table>\n<thead><tr>'
        "<th>Aggregate</th><th>Availability zone</th>"
        '<th class="num">Hypervisors</th><th class="num">Instances</th>'
        '<th class="num">vCPUs used</th>'
        "</tr></thead>\n<tbody>\n" + "\n".join(rows) + "\n</tbody></table></div>\n"
        '<p class="meta">A hypervisor in several aggregates is counted in each '
        "of them; the totals above count it once.</p>\n" + unplaced_note
    )
    return page("Hypervisor usage", body)


def render_instances(instances: list[Instance]) -> str:
    if not instances:
        return '<p class="empty">No instances on this hypervisor.</p>'
    rows = []
    for i in instances:
        rows.append(
            "<tr>"
            f'<td>{esc(i.name)}<br><span class="id">{esc(i.id)}</span></td>'
            f"<td>{esc(i.status)}</td>"
            f"<td>{esc(i.flavor_name)}</td>"
            f'<td class="num">{fmt_num(i.vcpus)}</td>'
            f'<td class="num">{fmt_ram(i.ram_mb)}</td>'
            f'<td class="num">{fmt_disk(i.disk_gb)}</td>'
            f"<td>{esc(i.project_name) or '&ndash;'}</td>"
            f'<td class="id">{esc(i.project_id)}</td>'
            "</tr>"
        )
    return (
        '<div class="scroll"><table>\n<thead><tr>'
        "<th>Instance</th><th>Status</th><th>Flavor</th>"
        '<th class="num">vCPUs</th><th class="num">RAM</th><th class="num">Disk</th>'
        "<th>Project</th><th>Project ID</th>"
        "</tr></thead>\n<tbody>\n" + "\n".join(rows) + "\n</tbody></table></div>"
    )


def sort_header(label: str, key: str, num: bool = False, initial: str = "none") -> str:
    cls = ' class="num"' if num else ""
    return (
        f'<div role="columnheader" aria-sort="{initial}"{cls}>'
        f'<button type="button" class="sort" data-key="{key}" onclick="sortList(this)">'
        f"{esc(label)}</button></div>"
    )


def render_list(
    rows: list[tuple[str, str, str | None, list[Instance], str | None]], first_label: str
) -> str:
    """Render an expandable list, sortable by name, instance count and vCPUs.

    Each row is (name, sub-line, state cell HTML or None, instances, warning).
    A row with a warning is shaded red with the warning as its tooltip. Rows
    with no state column use the narrower three-column layout.
    """
    with_state = any(row[2] is not None for row in rows)
    grid = "hv-row" if with_state else "hv-row cols3"
    items = []
    for name, sub, state_html, instances, warning in rows:
        vcpus = sum(i.vcpus or 0 for i in instances)
        over = f' over" title="{esc(warning)}' if warning else ""
        items.append(
            f'<details class="hv{over}" data-name="{esc(name.lower())}" '
            f'data-instances="{len(instances)}" data-vcpus="{vcpus}">\n'
            f'<summary class="{grid}">'
            f'<div class="name">{esc(name)}'
            + (f'<div class="sub">{esc(sub)}</div>' if sub else "")
            + "</div>"
            + (f'<div class="state">{state_html}</div>' if with_state else "")
            + f'<div class="num">{fmt_num(len(instances))}</div>'
            f'<div class="num">{fmt_num(vcpus)}</div>'
            "</summary>\n"
            f'<div class="instances">{render_instances(instances)}</div>\n</details>'
        )
    head = (
        f'<div class="{grid} list-head" role="row" data-sort-key="name" data-sort-dir="asc">'
        + sort_header(first_label, "name", initial="ascending")
        + ('<div class="state">State / status</div>' if with_state else "")
        + sort_header("Instances", "instances", num=True)
        + sort_header("vCPUs used", "vcpus", num=True)
        + "</div>\n"
    )
    return (
        '<div class="toolbar"><button type="button" onclick="setAll(true)">Expand all</button>'
        '<button type="button" onclick="setAll(false)">Collapse all</button></div>\n'
        '<div class="list">\n' + head + "\n".join(items) + "\n</div>\n"
    )


def render_aggregate(agg: Aggregate, meta: str) -> str:
    rows = []
    for hv in agg.hypervisors:
        state_cls = "up" if hv.state == "up" else "down"
        limit = None
        if hv.vcpu_limit is not None:
            limit = (
                f"vCPU limit {fmt_limit(hv.vcpu_limit)} "
                f"({hv.vcpus_physical:,} × {hv.cpu_allocation_ratio:g})"
            )
        parts = (hv.host, hv.hypervisor_type, limit)
        sub = " · ".join(x for x in parts if x and x != hv.name)
        state_html = f'<span class="{state_cls}">{esc(hv.state)}</span> / {esc(hv.status)}'
        warning = None
        if hv.over_vcpu_limit:
            warning = (
                f"Oversubscribed: {hv.vcpus_used:,} vCPUs allocated, "
                f"limit {fmt_limit(hv.vcpu_limit)}"
            )
        rows.append((hv.name, sub, state_html, hv.instances, warning))
    over = sum(hv.over_vcpu_limit for hv in agg.hypervisors)
    if rows:
        listing = render_list(rows, "Hypervisor")
        if over:
            listing = (
                f'<p class="meta"><span class="legend"></span>{over:,} '
                f"hypervisor{'s' if over != 1 else ''} shaded red "
                f"{'have' if over != 1 else 'has'} more vCPUs allocated than "
                "the limit set in Placement: (physical vCPUs − reserved) × "
                "cpu_allocation_ratio.</p>\n" + listing
            )
        elif not any(hv.vcpu_limit is not None for hv in agg.hypervisors):
            listing = (
                '<p class="meta">vCPU limits are not available from Placement, '
                "so oversubscription is not shown.</p>\n" + listing
            )
    else:
        listing = '<p class="empty">This aggregate has no hypervisors.</p>\n'
    az = f" · availability zone {esc(agg.availability_zone)}" if agg.availability_zone else ""
    body = (
        '<p><a href="index.html">&larr; All aggregates</a></p>\n'
        f"<h1>{esc(agg.name)}</h1>\n"
        f'<p class="meta">{meta}{az}</p>\n'
        '<div class="stats">'
        + stat(len(agg.hypervisors), "hypervisors")
        + stat(agg.instance_count, "instances")
        + stat(agg.vcpus_used, "vCPUs used")
        + (stat(over, "over vCPU limit") if over else "")
        + "</div>\n"
        + listing
    )
    return page(f"{agg.name} – hypervisor usage", body, LIST_JS)


def render_unplaced(unplaced: list[Instance], meta: str) -> str:
    by_status: dict[str, list[Instance]] = collections.defaultdict(list)
    for i in unplaced:
        by_status[i.status].append(i)
    rows = [(status, "", None, by_status[status], None) for status in sorted(by_status)]
    if rows:
        listing = render_list(rows, "Instance state")
    else:
        listing = '<p class="empty">Every instance is on a hypervisor.</p>\n'
    body = (
        '<p><a href="index.html">&larr; All aggregates</a></p>\n'
        "<h1>Instances not on a hypervisor</h1>\n"
        f'<p class="meta">{meta}</p>\n'
        '<div class="stats">'
        + stat(len(by_status), "states")
        + stat(len(unplaced), "instances")
        + stat(sum(i.vcpus or 0 for i in unplaced), "vCPUs (flavor)")
        + "</div>\n"
        '<p class="meta">Instances with no hypervisor recorded, e.g. never scheduled '
        "(BUILD/ERROR) or shelved-offloaded, grouped by instance status.</p>\n"
        + listing
    )
    return page("Instances not on a hypervisor", body, LIST_JS)


@dataclasses.dataclass
class FlavorGroup:
    name: str
    vcpus: int | None
    ram_mb: int | None
    disk_gb: int | None
    instances: list[tuple[Instance, str | None]]  # (instance, hypervisor name)

    @property
    def vcpus_used(self) -> int:
        return sum(i.vcpus or 0 for i, _ in self.instances)


@dataclasses.dataclass
class FlavorType:
    name: str
    flavors: list[FlavorGroup]  # in vCPU order

    @property
    def instances(self) -> list[tuple[Instance, str | None]]:
        return [pair for f in self.flavors for pair in f.instances]

    @property
    def vcpus_used(self) -> int:
        return sum(f.vcpus_used for f in self.flavors)


def flavor_type(name: str) -> str:
    """The <type> of a <type>.<size> flavor name."""
    prefix, dot, _ = name.partition(".")
    return prefix if dot and prefix else NO_TYPE


def group_by_flavor(aggregates, unplaced) -> list[FlavorType]:
    """Every instance, grouped by flavor type, then by flavor in vCPU order.

    A flavor is keyed by name and specs, so one that was redefined under the
    same name, or deleted since (unknown specs), gets a group of its own.
    """
    hypervisors = {hv.name: hv for agg in aggregates for hv in agg.hypervisors}
    placed = [(i, hv.name) for hv in hypervisors.values() for i in hv.instances]
    flavors: dict[tuple, FlavorGroup] = {}
    for instance, hv_name in placed + [(i, None) for i in unplaced]:
        key = (instance.flavor_name, instance.vcpus, instance.ram_mb, instance.disk_gb)
        if key not in flavors:
            flavors[key] = FlavorGroup(*key, instances=[])
        flavors[key].instances.append((instance, hv_name))

    def none_last(value):
        return (value is None, value or 0)

    types: dict[str, FlavorType] = {}
    for flavor in flavors.values():
        flavor.instances.sort(key=lambda pair: (pair[0].name.lower(), pair[0].id))
        type_name = flavor_type(flavor.name)
        types.setdefault(type_name, FlavorType(type_name, [])).flavors.append(flavor)
    for t in types.values():
        t.flavors.sort(
            key=lambda f: (none_last(f.vcpus), none_last(f.ram_mb), none_last(f.disk_gb), f.name.lower())
        )
    return sorted(types.values(), key=lambda t: (t.name == NO_TYPE, t.name.lower()))


def flavor_anchor(n: int) -> str:
    return f"size-{n}"


def fmt_specs(f: FlavorGroup) -> str:
    vcpus = "&ndash; vCPUs" if f.vcpus is None else f"{f.vcpus:,} vCPU{'s' if f.vcpus != 1 else ''}"
    return f"{vcpus} · {fmt_ram(f.ram_mb)} RAM · {fmt_disk(f.disk_gb)} disk"


def render_flavor_index(types: list[FlavorType], filenames, meta) -> str:
    bodies = []
    for ftype, filename in zip(types, filenames):
        rows = [
            '<tr><th colspan="4">'
            f'<a href="{esc(filename)}">{esc(ftype.name)}</a></th>'
            f'<td class="num">{fmt_num(len(ftype.instances))}</td>'
            f'<td class="num">{fmt_num(ftype.vcpus_used)}</td></tr>'
        ]
        for n, f in enumerate(ftype.flavors, start=1):
            rows.append(
                "<tr>"
                f'<td class="size"><a href="{esc(filename)}#{flavor_anchor(n)}">{esc(f.name)}</a></td>'
                f'<td class="num">{fmt_num(f.vcpus)}</td>'
                f'<td class="num">{fmt_ram(f.ram_mb)}</td>'
                f'<td class="num">{fmt_disk(f.disk_gb)}</td>'
                f'<td class="num">{fmt_num(len(f.instances))}</td>'
                f'<td class="num">{fmt_num(f.vcpus_used)}</td>'
                "</tr>"
            )
        bodies.append('<tbody class="type">\n' + "\n".join(rows) + "\n</tbody>")
    table = (
        '<div class="scroll"><table>\n<thead><tr>'
        '<th>Flavor</th><th class="num">vCPUs</th><th class="num">RAM</th>'
        '<th class="num">Disk</th><th class="num">Instances</th>'
        '<th class="num">vCPUs used</th>'
        "</tr></thead>\n" + "\n".join(bodies) + "\n</table></div>\n"
        if bodies
        else '<p class="empty">There are no instances.</p>\n'
    )
    body = (
        '<p><a href="index.html">&larr; Hypervisor usage</a></p>\n'
        "<h1>Instances by flavor</h1>\n"
        f'<p class="meta">{meta}</p>\n'
        '<div class="stats">'
        + stat(len(types), "flavor types")
        + stat(sum(len(t.flavors) for t in types), "flavors in use")
        + stat(sum(len(t.instances) for t in types), "instances")
        + stat(sum(t.vcpus_used for t in types), "vCPUs used")
        + "</div>\n"
        + table
        + '<p class="meta">Flavors are grouped by type (the part of the name before '
        "the first dot) and listed in vCPU order. Includes instances not on any "
        "hypervisor. A flavor whose specs changed, or that has been deleted, is listed "
        "once per set of specs.</p>\n"
    )
    return page("Instances by flavor", body)


def sortable_th(label: str, initial: str = "none", extra: str = "") -> str:
    return (
        f'<th aria-sort="{initial}"><button type="button" class="sort" '
        f'onclick="sortTable(this)">{esc(label)}</button>{extra}</th>'
    )


def render_flavor_type(ftype: FlavorType, meta) -> str:
    statuses = sorted({i.status for i, _ in ftype.instances})
    options = '<option value="">All</option>' + "".join(
        f'<option value="{esc(st)}">{esc(st)}</option>' for st in statuses
    )

    def state_filter(label: str) -> str:
        return (
            f'<select class="state-filter" aria-label="{label}" '
            f'onchange="filterState(this.value)">{options}</select>'
        )

    head = (
        "<thead><tr>"
        + sortable_th("Instance", initial="ascending")
        + sortable_th("State", extra=state_filter("Filter by state"))
        + sortable_th("Hypervisor")
        + sortable_th("Launched")
        + sortable_th("Project")
        + sortable_th("Project ID")
        + "</tr></thead>\n"
    )
    sizes = []
    for n, f in enumerate(ftype.flavors, start=1):
        rows = []
        for i, hv_name in f.instances:
            rows.append(
                f'<tr data-status="{esc(i.status)}">'
                f'<td data-sort="{esc(i.name.lower())} {esc(i.id)}">'
                f'{esc(i.name)}<br><span class="id">{esc(i.id)}</span></td>'
                f'<td data-sort="{esc(i.status)}">{esc(i.status)}</td>'
                f'<td data-sort="{esc(hv_name or "")}">{esc(hv_name) if hv_name else "&ndash;"}</td>'
                f'<td data-sort="{esc(i.launched_at or "")}">{fmt_launched(i.launched_at)}</td>'
                f'<td data-sort="{esc(i.project_name.lower())}">{esc(i.project_name) or "&ndash;"}</td>'
                f'<td class="id" data-sort="{esc(i.project_id)}">{esc(i.project_id)}</td>'
                "</tr>"
            )
        sizes.append(
            f'<details class="flavor" id="{flavor_anchor(n)}">\n'
            '<summary class="hv-row cols3">'
            f'<div class="name">{esc(f.name)}'
            f'<div class="sub">{fmt_specs(f)}<span class="shown"></span></div></div>'
            f'<div class="num">{fmt_num(len(f.instances))}</div>'
            f'<div class="num">{fmt_num(f.vcpus_used)}</div>'
            "</summary>\n"
            '<div class="instances"><div class="scroll"><table class="filterable">\n'
            + head
            + "<tbody>\n"
            + "\n".join(rows)
            + "\n</tbody></table></div></div>\n</details>"
        )
    body = (
        f'<p><a href="{FLAVOR_INDEX_PAGE}">&larr; All flavors</a></p>\n'
        f"<h1>{esc(ftype.name)}</h1>\n"
        f'<p class="meta">{meta}</p>\n'
        '<div class="stats">'
        + stat(len(ftype.flavors), "sizes")
        + stat(len(ftype.instances), "instances")
        + stat(ftype.vcpus_used, "vCPUs used")
        + stat(len({i.project_id for i, _ in ftype.instances}), "projects")
        + "</div>\n"
        '<div class="toolbar"><button type="button" onclick="setAll(true)">Expand all</button>'
        '<button type="button" onclick="setAll(false)">Collapse all</button>'
        f"<label>State {state_filter('Filter all sizes by state')}</label></div>\n"
        '<div class="list">\n'
        '<div class="hv-row cols3 list-head"><div>Size (in vCPU order)</div>'
        '<div class="num">Instances</div><div class="num">vCPUs used</div></div>\n'
        + "\n".join(sizes)
        + "\n</div>\n"
    )
    return page(f"{ftype.name} – instances by flavor", body, TABLE_JS)


def write_report(
    aggregates, unplaced, output_dir, cloud_name, collected_at: float, from_cache: bool = False
) -> dict[str, str]:
    """Write the pages to output_dir and return them as {filename: content}."""
    os.makedirs(output_dir, exist_ok=True)
    when = datetime.datetime.fromtimestamp(collected_at).astimezone()
    meta = f"Cloud {esc(cloud_name)} · data collected {esc(when.strftime('%Y-%m-%d %H:%M %Z'))}"
    if from_cache:
        meta += " (cached)"

    filenames = [
        f"aggregate-{n:03d}-{slugify(agg.name)}.html"
        for n, agg in enumerate(aggregates, start=1)
    ]
    files = {
        "style.css": CSS,
        "index.html": render_index(aggregates, filenames, unplaced, meta),
        UNPLACED_PAGE: render_unplaced(unplaced, meta),
    }
    for agg, filename in zip(aggregates, filenames):
        files[filename] = render_aggregate(agg, meta)

    flavor_types = group_by_flavor(aggregates, unplaced)
    flavor_filenames = [
        f"flavor-{n:03d}-{slugify(ftype.name)}.html"
        for n, ftype in enumerate(flavor_types, start=1)
    ]
    files[FLAVOR_INDEX_PAGE] = render_flavor_index(flavor_types, flavor_filenames, meta)
    for ftype, filename in zip(flavor_types, flavor_filenames):
        files[filename] = render_flavor_type(ftype, meta)

    for filename, content in files.items():
        with open(os.path.join(output_dir, filename), "w", encoding="utf-8") as f:
            f.write(content)
    print(f"wrote {len(files)} files to {output_dir}")
    return files


def parse_s3_url(url: str) -> tuple[str, str]:
    """Split s3://bucket/some/prefix into (bucket, "some/prefix")."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError(f"expected s3://bucket[/prefix], got {url!r}")
    return parsed.netloc, parsed.path.strip("/")


def connect_s3(s3_url: str, endpoint_url: str | None):
    """Return an S3 client after checking the bucket is reachable.

    Called before the OpenStack queries so a bad endpoint, bucket or
    credentials fail fast. HeadBucket proves the credentials work and can see
    the bucket; write permission is only exercised by the upload itself.
    """
    try:
        import boto3
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
    except ImportError:
        sys.exit("error: --s3-url needs boto3: pip install boto3")

    bucket, _ = parse_s3_url(s3_url)
    where = f" at {endpoint_url}" if endpoint_url else ""
    # boto3 >= 1.36 adds CRC checksums by default, sending uploads as
    # aws-chunked with no Content-Length, which Ceph RGW and other
    # S3-compatible stores reject (MissingContentLength). Only use checksums
    # where the API requires them; AWS S3 accepts either.
    config = Config(
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )
    s3 = boto3.client("s3", endpoint_url=endpoint_url, config=config)
    try:
        s3.head_bucket(Bucket=bucket)
    except NoCredentialsError:
        sys.exit(
            "error: no S3 credentials found; set AWS_ACCESS_KEY_ID and "
            "AWS_SECRET_ACCESS_KEY, AWS_PROFILE, or ~/.aws/credentials"
        )
    except ClientError as e:
        # HeadBucket has no response body, so S3 only gives an HTTP status.
        code = e.response.get("Error", {}).get("Code", "")
        reason = {
            "404": "bucket does not exist",
            "NoSuchBucket": "bucket does not exist",
            "403": "access denied (check the keys and the bucket policy)",
            "400": "bad request (check the endpoint URL and region)",
            "301": "bucket is in a different region (set AWS_DEFAULT_REGION)",
        }.get(code, str(e))
        sys.exit(f"error: S3 check of bucket {bucket!r}{where} failed: {reason}")
    except BotoCoreError as e:
        sys.exit(f"error: cannot connect to S3{where}: {e}")
    print(f"S3 bucket {bucket}{where} is reachable")
    return s3


def upload_to_s3(s3, files: dict[str, str], s3_url: str, delete_stale: bool = False) -> None:
    from botocore.exceptions import BotoCoreError, ClientError

    bucket, prefix = parse_s3_url(s3_url)
    # Upload index.html last so it never links to pages that aren't there yet.
    names = sorted(files, key=lambda name: name == "index.html")
    try:
        for name in names:
            key = f"{prefix}/{name}" if prefix else name
            s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=files[name].encode("utf-8"),
                ContentType=CONTENT_TYPES.get(os.path.splitext(name)[1], "application/octet-stream"),
                CacheControl="no-cache",
            )
    except (BotoCoreError, ClientError) as e:
        sys.exit(f"error: S3 upload of {key} failed: {e}")
    location = f"s3://{bucket}/{prefix + '/' if prefix else ''}"
    print(f"uploaded {len(names)} files to {location}")

    if delete_stale:
        try:
            deleted = delete_stale_pages(s3, bucket, prefix, set(files))
        except (BotoCoreError, ClientError) as e:
            sys.exit(f"error: deleting stale pages from {location} failed: {e}")
        print(f"deleted {deleted} stale page(s) from {location}")


def delete_stale_pages(s3, bucket: str, prefix: str, current: set[str]) -> int:
    """Delete numbered pages directly under prefix that this run didn't write.

    Only keys matching NUMBERED_PAGE_RE are considered, so other objects that
    share the prefix (or a bucket-root upload) are never touched.
    """
    list_prefix = f"{prefix}/" if prefix else ""
    stale = []
    for listing in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=list_prefix, Delimiter="/"
    ):
        for obj in listing.get("Contents", []):
            name = obj["Key"][len(list_prefix):]
            if NUMBERED_PAGE_RE.fullmatch(name) and name not in current:
                stale.append(obj["Key"])

    for start in range(0, len(stale), 1000):  # DeleteObjects takes up to 1000 keys
        batch = stale[start:start + 1000]
        resp = s3.delete_objects(
            Bucket=bucket, Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True}
        )
        errors = resp.get("Errors", [])
        if errors:
            details = ", ".join(f"{e['Key']}: {e.get('Message', e.get('Code'))}" for e in errors)
            sys.exit(f"error: could not delete stale pages: {details}")
    for key in stale:
        print(f"  deleted s3://{bucket}/{key}")
    return len(stale)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--output-dir", default="hypervisor-report", help="directory to write the HTML pages to"
    )
    parser.add_argument(
        "--s3-url",
        metavar="s3://BUCKET[/PREFIX]",
        help="also upload the pages to this S3 location (requires boto3)",
    )
    parser.add_argument(
        "--s3-endpoint-url",
        metavar="URL",
        help="endpoint for S3-compatible storage (e.g. Ceph RGW); default is AWS",
    )
    parser.add_argument(
        "--s3-delete-stale",
        action="store_true",
        help="after uploading, delete aggregate-NNN-*.html and flavor-NNN-*.html pages "
        "under the S3 prefix "
        "that this run did not write (nothing else is deleted)",
    )
    parser.add_argument(
        "--cache-file",
        metavar="PATH",
        help="JSON file caching the OpenStack data "
        "(default: ~/.cache/hypervisor_usage/<cloud>-<region>.json)",
    )
    parser.add_argument(
        "--cache-timeout",
        type=float,
        default=DEFAULT_CACHE_TIMEOUT,
        metavar="MINUTES",
        help=f"reuse cached data younger than this (default {DEFAULT_CACHE_TIMEOUT}); "
        "0 means the cache never expires",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="ignore the cache and query OpenStack"
    )
    # Adds the standard --os-cloud, --os-auth-url, ... options (and OS_* env vars).
    config = openstack.config.OpenStackConfig()
    config.register_argparse_arguments(parser, argv)
    args = parser.parse_args(argv)
    if args.cache_timeout < 0:
        parser.error("--cache-timeout must be 0 (never expire) or more")
    if args.s3_delete_stale and not args.s3_url:
        parser.error("--s3-delete-stale requires --s3-url")
    if args.s3_url:
        try:
            parse_s3_url(args.s3_url)
        except ValueError as e:
            parser.error(str(e))

    s3 = connect_s3(args.s3_url, args.s3_endpoint_url) if args.s3_url else None

    # Resolving the cloud config doesn't contact OpenStack; the queries do.
    cloud_region = config.get_one(argparse=args)
    cloud, region = cloud_region.name, cloud_region.region_name or None
    cache_file = args.cache_file or default_cache_file(cloud, region)

    cached = None if args.refresh else load_cache(cache_file, cloud, region, args.cache_timeout)
    if cached:
        aggregates, unplaced, collected_at = cached
    else:
        conn = openstack.connection.Connection(config=cloud_region)
        collected_at = time.time()
        aggregates, unplaced = collect(conn)
        save_cache(cache_file, aggregates, unplaced, cloud, region, collected_at)

    files = write_report(
        aggregates, unplaced, args.output_dir, cloud, collected_at, from_cache=bool(cached)
    )
    if args.s3_url:
        upload_to_s3(s3, files, args.s3_url, args.s3_delete_stale)
    return 0


if __name__ == "__main__":
    sys.exit(main())
