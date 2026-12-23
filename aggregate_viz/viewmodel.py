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

"""Turn the aggregate inventory into cards and hypervisor tables for rendering.

Aggregates list *compute service hosts*. A hypervisor belongs to an
aggregate when its ``service.host`` is one of those hosts, so one host (for
example an Ironic conductor) can carry several hypervisors, and a hypervisor
can appear in several aggregates; those are also listed together in
``multi``. Hypervisors whose host is in no aggregate go into the synthetic
``unassigned`` group, which is always last. The real aggregates are
ordered by hypervisor count, largest first, then by name.

Hypervisor rows carry ``kernel`` (``{version, sys_descr, error, address,
history, changed}`` from the inventory's SNMP ``kernels``, or None), shown in
a Kernel column only when SNMP is configured (``kernels_known``). ``history``
is :func:`osviz.kernel_history.view` of the recorded versions, newest first.

Aggregates and hypervisors carry ``cli``, the ``openstack`` commands that
show the same details, and identifier rows carry ``copy_text`` (from
:func:`osviz.display.rows`); the detail panes give both copy buttons.
"""

from collections import defaultdict

from osviz.display import cli, rows
from osviz.ironic import node_from_hostname
from osviz.kernel_history import view as history_view

UNASSIGNED = "unassigned"
# Keys shown as their own table columns or sections rather than in "All fields".
_HV_SKIP = frozenset({"servers", "service", "cpu_info"})
_HV_FIRST = ("hypervisor_hostname", "id", "state", "status")


def hv_status(hv):
    """CSS status class: down is bad, up but disabled is a warning."""
    state, status = hv.get("state"), hv.get("status")
    if state == "down":
        return "bad"
    if status == "disabled":
        return "warn"
    if state == "up" and status == "enabled":
        return "ok"
    return "info"


def _host(hv):
    return (hv.get("service") or {}).get("host") or hv.get("hypervisor_hostname")


def usage(used, total, unit="", scale=1):
    """``{text, pct, level}`` for a usage bar, or None when Nova gave no figures."""
    if used is None or total is None:
        return None
    if not total:
        return {"text": "n/a", "pct": 0, "level": "info"}
    pct = round(100 * used / total)
    level = "bad" if pct >= 95 else "warn" if pct >= 85 else "ok"
    u, t = used / scale, total / scale
    num = lambda v: f"{v:.0f}" if scale == 1 or v >= 100 else f"{v:.1f}"  # noqa: E731
    return {"text": f"{num(u)} / {num(t)}{unit} ({pct}%)", "pct": min(pct, 100), "level": level}


def _sum(hvs, key):
    values = [hv.get(key) for hv in hvs]
    if not values or any(v is None for v in values):
        return None
    return sum(values)


def kernel(result):
    """``{version, sys_descr, error, address, history, changed}`` for one hypervisor's SNMP result, or None."""
    if not result:
        return None
    history = history_view(result.get("history"))
    return {"version": result.get("kernel"), "sys_descr": result.get("sys_descr"),
            "error": result.get("error"), "address": result.get("address"),
            "history": history, "changed": len(history) > 1}


def _hypervisor_row(hv, group_dom, service, memberships, current, kernels=None):
    """Table row and detail panel content for one hypervisor within one group."""
    k = kernel((kernels or {}).get(hv["id"]))
    dom_id = f"{group_dom}--hv-{hv['id']}"
    servers = hv.get("servers") or []
    others = [name for name in memberships if name != current]
    service = service or {}
    reason = (hv.get("service") or {}).get("disabled_reason") or service.get("disabled_reason")
    return {
        "dom_id": dom_id,
        "hv_id": str(hv["id"]),
        "name": hv.get("hypervisor_hostname") or hv["id"],
        "host": _host(hv),
        "state": hv.get("state"),
        "status": hv.get("status"),
        "status_class": hv_status(hv),
        "disabled_reason": reason,
        "type": " ".join(str(v) for v in (hv.get("hypervisor_type"), hv.get("hypervisor_version")) if v),
        "host_ip": hv.get("host_ip"),
        "zone": service.get("zone"),
        "vcpu": usage(hv.get("vcpus_used"), hv.get("vcpus")),
        "ram": usage(hv.get("memory_mb_used"), hv.get("memory_mb"), " GiB", 1024),
        "disk": usage(hv.get("local_gb_used"), hv.get("local_gb"), " GB"),
        # running_vms is gone from Nova >= 2.88; the server list still gives a count.
        "vms": hv.get("running_vms") if hv.get("running_vms") is not None else (
            len(servers) if "servers" in hv else None),
        "other_aggregates": others,
        "kernel": k,
        "snmp": [{"key": key, "value": value, "pre": False, "copy_text": copy}
                 for key, value, copy in (("address", k["address"], k["address"]),
                                          ("sysDescr.0", k["sys_descr"], None),
                                          ("kernel", k["version"], k["version"]),
                                          ("error", k["error"], None)) if value] if k else [],
        "search": " ".join(str(v) for v in (hv.get("hypervisor_hostname"), _host(hv), hv.get("host_ip"),
                                            hv.get("state"), hv.get("status"), *others,
                                            (k or {}).get("version")) if v).lower(),
        "details": rows(hv, skip=_HV_SKIP, first=_HV_FIRST),
        "service": rows(service) if service else [],
        "cpu_info": rows({"cpu_info": hv.get("cpu_info")}) if hv.get("cpu_info") else [],
        "servers": sorted(servers, key=lambda s: (s.get("name") or "").lower()),
        "servers_known": "servers" in hv,
        # An Ironic hypervisor is a bare metal node: its instances run on it (osviz/_baremetal.html).
        "baremetal_node": node_from_hostname(hv.get("hypervisor_hostname"), hv.get("hypervisor_type") or None),
        "cli": [c for c in (
            cli("hypervisor", "show", hv["id"]),
            cli("compute", "service", "list", "--host", _host(hv), "--service", "nova-compute"),
            cli("server", "list", "--all-projects", "--host", _host(hv)),
        ) if c],
    }


def _group(dom_id, name, agg, hvs, missing_hosts, services, memberships, synthetic=False, kernels=None):
    by_status = defaultdict(int)
    for hv in hvs:
        by_status[hv_status(hv)] += 1
    metadata = (agg or {}).get("metadata") or {}
    hv_rows = [
        _hypervisor_row(hv, dom_id, services.get(_host(hv)), memberships.get(_host(hv), []), name, kernels)
        for hv in sorted(hvs, key=lambda h: (h.get("hypervisor_hostname") or "").lower())
    ]
    vms = [r["vms"] for r in hv_rows]
    return {
        "dom_id": dom_id,
        "name": name,
        "synthetic": synthetic,
        "id": (agg or {}).get("id"),
        "availability_zone": (agg or {}).get("availability_zone"),
        "metadata": sorted(metadata.items()),
        "metadata_rows": [{"key": k, "value": str(v), "pre": False, "copy_text": None}
                          for k, v in sorted(metadata.items())],
        "host_count": len((agg or {}).get("hosts") or []) if agg else len({_host(hv) for hv in hvs}),
        "hypervisor_count": len(hvs),
        "up": sum(1 for hv in hvs if hv.get("state") == "up"),
        "disabled": sum(1 for hv in hvs if hv.get("status") == "disabled"),
        "status_class": ("bad" if by_status["bad"] else "warn" if by_status["warn"]
                         else "ok" if hvs else "info"),
        "dots": [{"status": r["status_class"], "label": f"{r['name']}: {r['state']}, {r['status']}"}
                 for r in hv_rows],
        "vcpu": usage(_sum(hvs, "vcpus_used"), _sum(hvs, "vcpus")),
        "ram": usage(_sum(hvs, "memory_mb_used"), _sum(hvs, "memory_mb"), " GiB", 1024),
        "vms": sum(vms) if vms and None not in vms else None,
        "hypervisors": hv_rows,
        "missing_hosts": [{"host": h, "service": services.get(h)} for h in missing_hosts],
        "details": rows(agg, skip={"hosts", "metadata"}) if agg else [],
        "cli": [cli("aggregate", "show", agg["id"])] if agg and agg.get("id") is not None else [],
    }


# ?show=<key>: list only the hypervisors in that state (the topbar's down/disabled counts link here).
SHOW = {
    "down": ("down", lambda hv: hv.get("state") == "down"),
    "disabled": ("disabled", lambda hv: hv.get("status") == "disabled"),
}


def build(inventory, show=None):
    """Return the template context: totals and one group per aggregate plus ``unassigned``.

    ``show`` (a :data:`SHOW` key) keeps only the hypervisors in that state, and only the
    aggregates that have any; an unknown value shows everything.
    """
    show = show if show in SHOW else None
    keep = SHOW[show][1] if show else (lambda hv: True)
    services = {s.get("host"): s for s in inventory.get("services") or []}
    kernels = inventory.get("kernels")
    hv_by_host = defaultdict(list)
    for hv in inventory.get("hypervisors") or []:
        hv_by_host[_host(hv)].append(hv)

    memberships = defaultdict(list)  # host -> aggregate names
    agg_dom = {}                      # aggregate name -> card DOM id
    for agg in inventory.get("aggregates") or []:
        name = agg.get("name") or str(agg.get("id"))
        agg_dom[name] = f"agg-{agg['id']}"
        for host in agg.get("hosts") or []:
            memberships[host].append(name)

    groups = []
    for agg in inventory.get("aggregates") or []:
        hosts = agg.get("hosts") or []
        hvs = [hv for host in hosts for hv in hv_by_host.get(host, [])]
        missing = [host for host in hosts if host not in hv_by_host]
        groups.append(_group(f"agg-{agg['id']}", agg.get("name") or str(agg["id"]), agg, hvs,
                             missing, services, memberships, kernels=kernels))

    unassigned = [hv for host, hvs in hv_by_host.items() if host not in memberships for hv in hvs]
    groups.append(_group(f"agg-{UNASSIGNED}", UNASSIGNED, None, unassigned, [], services,
                         memberships, synthetic=True, kernels=kernels))
    groups.sort(key=lambda g: (g["synthetic"], -g["hypervisor_count"], g["name"].lower()))
    if show:
        for g in groups:
            g["hypervisors"] = [r for r in g["hypervisors"] if keep(r)]
            g["missing_hosts"] = []
        groups = [g for g in groups if g["hypervisors"]]
    for g in groups:
        g["shown"] = len(g["hypervisors"])

    # Hypervisors whose host is in two or more aggregates: most memberships first.
    multi = []
    for host, names in memberships.items():
        if len(names) < 2:
            continue
        for hv in hv_by_host.get(host, []):
            multi.append({
                "name": hv.get("hypervisor_hostname") or hv["id"],
                "host": host,
                "state": hv.get("state"),
                "status": hv.get("status"),
                "status_class": hv_status(hv),
                "aggregates": [{"name": n, "dom_id": agg_dom[n],
                                "row_id": f"{agg_dom[n]}--hv-{hv['id']}"}
                               for n in sorted(names, key=str.lower)],
            })
    multi.sort(key=lambda m: (-len(m["aggregates"]), m["name"].lower()))
    multi_total = len(multi)
    multi = [m for m in multi if keep(m)]

    hypervisors = inventory.get("hypervisors") or []
    usage_known = any(hv.get("vcpus") is not None for hv in hypervisors)

    # The map (aggregates-map.js): every hypervisor once, with the groups it belongs to.
    rows_by_hv = defaultdict(dict)   # hypervisor id -> {group dom id: row dom id}
    vms_by_hv = {}
    for g in groups:
        for r in g["hypervisors"]:
            rows_by_hv[r["hv_id"]][g["dom_id"]] = r["dom_id"]
            vms_by_hv[r["hv_id"]] = r["vms"]
    hv_map = []
    for hv in sorted(hypervisors, key=lambda h: (h.get("hypervisor_hostname") or "").lower()):
        if not keep(hv):
            continue
        member_of = rows_by_hv.get(str(hv["id"]), {})
        hv_map.append({
            "id": str(hv["id"]), "name": hv.get("hypervisor_hostname") or str(hv["id"]),
            "state": hv.get("state"), "status": hv.get("status"), "status_class": hv_status(hv),
            "vms": vms_by_hv.get(str(hv["id"])), "groups": list(member_of), "rows": member_of,
        })
    agg_map = [{"id": g["dom_id"], "name": g["name"], "synthetic": g["synthetic"], "count": g["hypervisor_count"]}
               for g in groups if g["hypervisor_count"]]
    kernels_known = kernels is not None
    return {
        "fetched_at": inventory.get("fetched_at"),
        "show": show,
        "show_label": SHOW[show][0] if show else None,
        "shown": sum(1 for hv in hypervisors if keep(hv)),
        "groups": groups,
        "multi": multi,
        "map": {"aggregates": agg_map, "hypervisors": hv_map},
        "totals": {
            "aggregates": len(inventory.get("aggregates") or []),
            "hypervisors": len(hypervisors),
            "unassigned": len(unassigned),
            "multi": multi_total,
            "down": sum(1 for hv in hypervisors if hv.get("state") == "down"),
            "disabled": sum(1 for hv in hypervisors if hv.get("status") == "disabled"),
        },
        "usage_known": usage_known,
        "kernels_known": kernels_known,
        # Columns in the hypervisor table: 9 always, 3 usage bars, 1 kernel.
        "columns": 9 + 3 * usage_known + kernels_known,
        "microversion": inventory.get("microversion"),
        "warnings": inventory.get("warnings") or [],
    }
