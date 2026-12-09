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

"""Group flavours by type and size, and work out each one's eligible hypervisors.

A flavour named ``<type>.<size>`` (exactly one dot, e.g. ``m1.large``) goes
into the group of its type; any other name (``tiny``, ``gpu.a100.large``)
goes into the "Special cases" group, always last. Groups are sorted by type
name (numbers compared as numbers), flavours within a group by size: vCPUs,
then RAM, then disk, then name.

Each flavour gets three bars, vCPUs, RAM and disk, relative to the largest
of each in its group, and the number of hypervisors that Nova's
AggregateInstanceExtraSpecsFilter allows (:mod:`.eligibility`), plus the
number of instances using it (by ID, plus by name for servers that embed the
flavour, microversion 2.47+, so a deleted flavour's instances count towards a
listed one of the same name).
"""

import re

from osviz.display import cli, fmt, identifier

from . import eligibility

SPECIAL = "Special cases"
NAME_RE = re.compile(r"([^.\s]+)\.([^.\s]+)")
ATTRS = (("vcpus", "vCPUs"), ("ram", "RAM"), ("disk", "Disk"))


def natural_key(text):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", (text or "").lower())]


def split_name(name):
    """``(type, size)`` for a ``<type>.<size>`` name, else None."""
    m = NAME_RE.fullmatch(name or "")
    return (m.group(1), m.group(2)) if m else None


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def ram_text(mb):
    if mb >= 1024 and mb % 1024 == 0:
        return f"{mb // 1024} GiB"
    if mb >= 1024:
        return f"{mb / 1024:.1f} GiB"
    return f"{mb} MiB"


def _value_text(attr, value):
    return {"vcpus": str(value), "ram": ram_text(value), "disk": f"{value} GB"}[attr]


def hypervisors(inventory):
    """Hypervisors as ``{name, host, state, status, type}``, sorted by name; None if unknown."""
    if inventory.get("hypervisors") is None or inventory.get("aggregates") is None:
        return None
    out = []
    for h in inventory["hypervisors"]:
        out.append({"id": h.get("id"), "name": h.get("hypervisor_hostname") or "?",
                    "host": ((h.get("service") or {}).get("host")), "state": h.get("state"),
                    "status": h.get("status"), "type": h.get("hypervisor_type")})
    return sorted(out, key=lambda h: natural_key(h["name"]))


def evaluate(flavor, hvs, metadata):
    """Every hypervisor with ``eligible`` and its ``checks`` for this flavour."""
    reqs = eligibility.requirements(flavor.get("extra_specs"))
    out = []
    for hv in hvs:
        ok, checks = eligibility.check(reqs, metadata.get(hv["host"]) or {})
        out.append(dict(hv, eligible=ok, checks=checks))
    return reqs, out


def access(f, projects):
    """The projects that may use a private flavour, ``[{id, name}]`` sorted by name; None if unknown
    (or public, which every project may use)."""
    if f.get("os-flavor-access:is_public", True) is not False:
        return None
    ids = f.get("access_project_ids")
    if ids is None:
        return None
    rows = [{"id": p, "name": (projects or {}).get(p)} for p in ids]
    return sorted(rows, key=lambda r: ((r["name"] or "~").lower(), r["id"]))


def instance_count(f, counts):
    """Instances using flavour ``f``; None if unknown."""
    if counts is None:
        return None
    return (counts.get("by_id") or {}).get(str(f.get("id")), 0) + (counts.get("by_name") or {}).get(f.get("name"), 0)


def _flavor(f, size, hvs, metadata, projects=None, counts=None):
    vcpus, ram, disk = _int(f.get("vcpus")), _int(f.get("ram")), _int(f.get("disk"))
    reqs, results = evaluate(f, hvs, metadata) if hvs is not None else (
        eligibility.requirements(f.get("extra_specs")), None)
    return {
        "id": str(f.get("id")), "name": f.get("name") or str(f.get("id")), "size": size,
        "vcpus": vcpus, "ram": ram, "disk": disk,
        "ephemeral": _int(f.get("OS-FLV-EXT-DATA:ephemeral")), "swap": _int(f.get("swap")),
        "public": f.get("os-flavor-access:is_public", True) is not False,
        "projects": access(f, projects),
        "instances": instance_count(f, counts),
        "disabled": bool(f.get("OS-FLV-DISABLED:disabled")),
        "requirements": reqs,
        "eligible": None if results is None else sum(1 for r in results if r["eligible"]),
        "hypervisors": None if results is None else len(results),
    }


def _pct(value, maximum):
    """Bar width: relative to the group's largest, at least 2% so a small non-zero value shows."""
    if not value:
        return 0
    pct = max(2, round(100 * value / maximum, 1))
    return int(pct) if pct == int(pct) else pct


def _bars(flavor, maxima):
    return [{"attr": attr, "label": label, "text": _value_text(attr, flavor[attr]),
             "pct": _pct(flavor[attr], maxima[attr])} for attr, label in ATTRS]


def _ranges(flavors):
    """``["1–16 vCPUs", "2–64 GiB", "20–160 GB"]``: each attribute's range in a group."""
    out = []
    for attr, _ in ATTRS:
        values = [x[attr] for x in flavors]
        lo, hi = min(values), max(values)
        text = _value_text(attr, lo) if lo == hi else f"{_value_text(attr, lo)}–{_value_text(attr, hi)}"
        out.append(f"{text} vCPUs" if attr == "vcpus" else text)
    return out


def build(inventory):
    hvs = hypervisors(inventory)
    metadata = eligibility.host_metadata(inventory.get("aggregates"))
    counts = inventory.get("instance_counts")
    groups = {}
    for f in inventory.get("flavors") or []:
        parts = split_name(f.get("name"))
        key = parts[0] if parts else None
        groups.setdefault(key, []).append(_flavor(f, parts[1] if parts else f.get("name"), hvs, metadata,
                                                      inventory.get("projects"), counts))

    out = []
    for key in sorted(groups, key=lambda k: (k is None, natural_key(k))):
        flavors = sorted(groups[key], key=lambda x: (x["vcpus"], x["ram"], x["disk"], natural_key(x["name"])))
        maxima = {attr: max(x[attr] for x in flavors) or 1 for attr, _ in ATTRS}
        for x in flavors:
            x["bars"] = _bars(x, maxima)
        out.append({
            "dom_id": "special-cases" if key is None else "type-" + re.sub(r"[^A-Za-z0-9_-]", "-", key),
            "type": key, "label": SPECIAL if key is None else key, "special": key is None,
            "flavors": flavors,
            "ranges": _ranges(flavors),
            "restricted": sum(1 for x in flavors if x["requirements"]),
            "private": sum(1 for x in flavors if not x["public"]),
            "all_private": all(not x["public"] for x in flavors),
            "instances": None if counts is None else sum(x["instances"] for x in flavors),
        })
    counted = sum(g["instances"] for g in out) if counts is not None else None
    return {"groups": out, "flavors": sum(len(g["flavors"]) for g in out), "fetched_at": inventory.get("fetched_at"),
            "instances": None if counts is None else counts.get("total", counted),
            # Instances whose flavour isn't listed (deleted, or a name/ID that matches none).
            "unmatched": None if counts is None else max(0, counts.get("total", counted) - counted),
            "types": sum(1 for g in out if not g["special"]),
            "hypervisors": None if hvs is None else len(hvs),
            "aggregates": len(inventory.get("aggregates") or []),
            "warnings": list(inventory.get("warnings") or [])}


def find(inventory, flavor_id):
    return next((f for f in inventory.get("flavors") or [] if str(f.get("id")) == flavor_id), None)


def detail(inventory, flavor_id):
    """The popup for one flavour: its details, extra specs and every hypervisor's eligibility; None if unknown."""
    f = find(inventory, flavor_id)
    if f is None:
        return None
    hvs = hypervisors(inventory)
    metadata = eligibility.host_metadata(inventory.get("aggregates"))
    parts = split_name(f.get("name"))
    flavor = _flavor(f, parts[1] if parts else f.get("name"), hvs, metadata, inventory.get("projects"),
                     inventory.get("instance_counts"))
    reqs, results = evaluate(f, hvs, metadata) if hvs is not None else (flavor["requirements"], None)
    specs = []
    for key, value in sorted((f.get("extra_specs") or {}).items()):
        scope, sep, rest = key.partition(":")
        specs.append({"key": key, "value": value,
                      "used": (not sep) or (scope == eligibility.SCOPE and bool(rest))})
    rows = []
    for key, value, copy in (("id", flavor["id"], True), ("name", flavor["name"], True),
                             ("vCPUs", flavor["vcpus"], False), ("RAM", ram_text(flavor["ram"]), False),
                             ("disk", f"{flavor['disk']} GB" if flavor["disk"] else "0 (boot from volume)", False),
                             ("ephemeral", f"{flavor['ephemeral']} GB" if flavor["ephemeral"] else None, False),
                             ("swap", ram_text(flavor["swap"]) if flavor["swap"] else None, False),
                             ("instances", flavor["instances"], False),
                             ("public", "yes" if flavor["public"] else "no (private)", False),
                             ("disabled", "yes" if flavor["disabled"] else None, False),
                             ("description", f.get("description"), False)):
        if value in (None, ""):
            continue
        rows.append({"key": key, "value": fmt(value, key)[0], "pre": False,
                     "copy_text": identifier(value) if copy else None})
    eligible = [r for r in results or [] if r["eligible"]]
    blocked = [dict(r, failed=[c for c in r["checks"] if not c["ok"]]) for r in results or [] if not r["eligible"]]
    return {
        "flavor": flavor, "rows": rows, "specs": specs, "requirements": sorted(reqs.items()),
        "known": results is not None, "eligible": eligible, "blocked": blocked,
        # flavor show also lists a private flavour's access_project_ids.
        "cli": [cli("flavor", "show", flavor["id"]), cli("aggregate", "list", "--long"),
                cli("server", "list", "--all-projects", "--flavor", flavor["id"])],
    }
