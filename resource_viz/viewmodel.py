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

"""Turn the Placement inventory into one grid cell per hypervisor (root resource provider).

A cell is a root provider, matched to its Nova hypervisor by UUID, else by
name. Nested providers (vGPUs, PCI devices, bandwidth) are listed inside their
root's cell. Root providers with no hypervisor (shared storage, for example)
get cells too, as do hypervisors with no provider. Cells are sorted by name,
with numbers compared as numbers (``compute-2`` before ``compute-10``).

Each resource class has ``capacity = (total - reserved) * allocation_ratio``,
which is what Placement lets consumers allocate, and a usage bar against it.
"""

import re

from osviz.display import cli
from osviz.ironic import node_of

# Shown first, in this order; other resource classes follow alphabetically.
CLASS_ORDER = ("VCPU", "PCPU", "MEMORY_MB", "DISK_GB")
LEVEL_WARN, LEVEL_BAD = 85, 95  # usage percentages for amber and red bars


def natural_key(text):
    """Sort key that compares runs of digits as numbers."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", (text or "").lower())]


def matches(cell, text):
    """Whether a cell matches the filter: a case-insensitive substring of its name or compute host."""
    text = (text or "").strip().lower()
    return not text or text in cell["search"]


def _num(value):
    if value is None:
        return "—"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.1f}"
    return f"{int(value):,}"


def _amount(rc, value):
    """A resource amount for display; memory in GiB."""
    if value is None:
        return "—"
    if rc == "MEMORY_MB":
        gib = value / 1024
        return f"{gib:,.0f} GiB" if gib >= 100 or gib.is_integer() else f"{gib:,.1f} GiB"
    if rc == "DISK_GB":
        return f"{_num(value)} GB"
    return _num(value)


def resource(rc, inv, used):
    """One resource class row: capacity, use and a usage bar."""
    total = inv.get("total") or 0
    reserved = inv.get("reserved") or 0
    ratio = inv.get("allocation_ratio")
    ratio = 1.0 if ratio is None else ratio
    capacity = max(total - reserved, 0) * ratio
    used = used or 0
    pct = round(100 * used / capacity) if capacity else (100 if used else 0)
    level = "bad" if pct >= LEVEL_BAD else "warn" if pct >= LEVEL_WARN else "ok"
    return {
        "rc": rc, "total": total, "reserved": reserved, "ratio": ratio, "capacity": capacity, "used": used,
        "free": capacity - used, "pct": pct, "bar": min(pct, 100), "level": level,
        "min_unit": inv.get("min_unit"), "max_unit": inv.get("max_unit"), "step_size": inv.get("step_size"),
        "text": f"{_amount(rc, used)} / {_amount(rc, capacity)} ({pct}%)",
        "detail": {"total": _num(total), "reserved": _num(reserved), "ratio": f"{ratio:g}",
                   "capacity": _num(capacity), "used": _num(used), "free": _num(capacity - used),
                   "units": " / ".join(_num(inv.get(k)) for k in ("min_unit", "max_unit", "step_size"))},
    }


def resources(provider):
    inventories = provider.get("inventories") or {}
    usages = provider.get("usages") or {}
    order = {rc: i for i, rc in enumerate(CLASS_ORDER)}
    classes = sorted(set(inventories) | set(usages), key=lambda rc: (order.get(rc, len(order)), rc))
    return [resource(rc, inventories.get(rc) or {}, usages.get(rc)) for rc in classes]


def _commands(uuid):
    return [c for c in (cli("resource", "provider", "show", uuid),
                        cli("resource", "provider", "inventory", "list", uuid),
                        cli("resource", "provider", "usage", "show", uuid)) if c]


def _status(hv):
    if not hv:
        return "info"
    if hv.get("state") == "down":
        return "bad"
    if hv.get("status") == "disabled":
        return "warn"
    return "ok" if hv.get("state") == "up" else "info"


def _cell(name, provider, hv, children):
    uuid = provider.get("uuid") if provider else None
    service = (hv or {}).get("service") or {}
    host = service.get("host")
    rows = resources(provider) if provider else []
    return {
        "dom_id": f"rp-{uuid or (hv or {}).get('id') or name}",
        "name": name,
        "uuid": uuid,
        "kind": "Hypervisor" if hv else "Resource provider",
        "hypervisor": {"id": hv.get("id"), "state": hv.get("state"), "status": hv.get("status"),
                       "type": hv.get("hypervisor_type"), "host_ip": hv.get("host_ip"), "host": host,
                       "disabled_reason": service.get("disabled_reason")} if hv else None,
        "status": _status(hv),
        "resources": rows,
        "warn": any(r["level"] != "ok" for r in rows),
        "children": [{"name": c.get("name"), "uuid": c["uuid"], "resources": resources(c),
                      "error": c.get("error"), "cli": _commands(c["uuid"])} for c in children],
        "error": (provider or {}).get("error") if provider else
                 "No Placement resource provider has this hypervisor's UUID or name.",
        "cli": _commands(uuid),
        "search": " ".join(x for x in (name, host) if x).lower(),
    }


def build(inventory, filter_text=""):
    """Grid cells sorted by name, each with ``shown`` set by the filter, plus totals."""
    providers = inventory.get("providers") or []
    hypervisors = inventory.get("hypervisors") or []
    by_uuid = {p["uuid"]: p for p in providers}
    roots, children = [], {}
    for p in providers:
        root = p.get("root_provider_uuid") or p["uuid"]
        if root == p["uuid"] or root not in by_uuid:
            roots.append(p)
        else:
            children.setdefault(root, []).append(p)

    hv_by_id = {str(h.get("id")): h for h in hypervisors}
    hv_by_name = {h.get("hypervisor_hostname"): h for h in hypervisors}
    used_hv = set()
    cells = []
    for p in roots:
        hv = hv_by_id.get(p["uuid"]) or hv_by_name.get(p.get("name"))
        if hv:
            used_hv.add(id(hv))
        kids = sorted(children.get(p["uuid"], []), key=lambda c: natural_key(c.get("name")))
        cells.append(_cell(p.get("name") or p["uuid"], p, hv, kids))
    for hv in hypervisors:
        if id(hv) not in used_hv:
            cells.append(_cell(hv.get("hypervisor_hostname") or str(hv.get("id")), None, hv, []))
    cells.sort(key=lambda c: natural_key(c["name"]))

    for c in cells:
        c["shown"] = matches(c, filter_text)

    totals = {}
    for c in cells:
        for r in c["resources"] + [r for k in c["children"] for r in k["resources"]]:
            t = totals.setdefault(r["rc"], {"capacity": 0, "used": 0})
            t["capacity"] += r["capacity"]
            t["used"] += r["used"]
    order = {rc: i for i, rc in enumerate(CLASS_ORDER)}
    summary = [resource(rc, {"total": t["capacity"], "allocation_ratio": 1.0}, t["used"])
               for rc, t in sorted(totals.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0]))]

    return {
        "fetched_at": inventory.get("fetched_at"),
        "cells": cells,
        "filter": filter_text or "",
        "shown": sum(1 for c in cells if c["shown"]),
        "hypervisors": sum(1 for c in cells if c["hypervisor"]),
        "providers": len(providers),
        "down": sum(1 for c in cells if c["status"] == "bad"),
        "disabled": sum(1 for c in cells if c["status"] == "warn"),
        "summary": summary,
        "warnings": list(inventory.get("warnings") or []),
    }


# -- instances on one compute host (each hypervisor name links there) --------

SERVER_STATUS = {"ACTIVE": "ok", "ERROR": "bad", "SHUTOFF": "off", "DELETED": "off", "SOFT_DELETED": "off"}


def networks(server):
    """Addresses like the CLI's Networks column: ``net=addr, addr; net2=addr``, networks by name."""
    return "; ".join(f"{net}=" + ", ".join(a.get("addr") or "?" for a in addrs)
                     for net, addrs in sorted((server.get("addresses") or {}).items()))


def instances(listing):
    """Rows for the host's instance list (the CLI's columns), sorted by name, then ID."""
    from .backend import image_id

    images = listing.get("images") or {}
    rows = []
    for s in listing.get("servers") or []:
        image = image_id(s)
        flavor = s.get("flavor") or {}
        rows.append({
            "id": s.get("id"), "name": s.get("name") or "", "status": s.get("status") or "",
            "state": SERVER_STATUS.get(s.get("status"), "warn"),
            "networks": networks(s),
            "image": (images.get(image) or image) if image else "N/A (booted from volume)",
            "flavor": flavor.get("original_name") or flavor.get("name") or flavor.get("id") or "",
            "baremetal_node": node_of(s),
        })
    rows.sort(key=lambda r: (natural_key(r["name"]), r["id"] or ""))
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"host": listing.get("host"), "rows": rows, "warnings": list(listing.get("warnings") or []),
            "fetched_at": listing.get("fetched_at"),
            "statuses": sorted(counts.items()),
            "cli": [cli("server", "list", "--all-projects", "--host", listing.get("host"))]}
