"""Turn a backend topology into diagram nodes, tiers and edges for rendering."""

import json

OPERATING_CLASS = {
    "ONLINE": "ok",
    "DEGRADED": "warn",
    "DRAINING": "warn",
    "ERROR": "bad",
    "OFFLINE": "bad",
    "NO_MONITOR": "info",
    "DISABLED": "off",
}
PROVISIONING_CLASS = {"ACTIVE": "ok", "ERROR": "bad", "DELETED": "off"}

# Fields drawn as part of the diagram rather than listed in "Details".
_STRUCTURAL = {"listeners", "pools", "members", "l7policies", "rules", "stats",
               "healthmonitor", "loadbalancers", "default_pool", "backend"}
_FIRST = ("name", "id", "description")
_BYTE_KEYS = {"bytes_in", "bytes_out"}


def status_class(op, prov):
    """CSS status class for a resource: provisioning problems win over operating."""
    prov_cls = PROVISIONING_CLASS.get(prov or "", "pending" if prov else "info")
    if prov_cls in ("bad", "pending"):
        return prov_cls
    return OPERATING_CLASS.get(op or "", "info")


def _human_bytes(n):
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def fmt(value, key=None):
    """Return ``(text, preformatted)`` for display."""
    if value is None or value == "":
        return "—", False
    if isinstance(value, bool):
        return ("true" if value else "false"), False
    if key in _BYTE_KEYS and isinstance(value, int):
        return f"{_human_bytes(value)} ({value:,})", False
    if isinstance(value, int):
        return f"{value:,}" if abs(value) >= 10000 else str(value), False
    if isinstance(value, (list, dict)):
        if not value:
            return "[]" if isinstance(value, list) else "{}", False
        if isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value):
            return ", ".join(str(v) for v in value), False
        return json.dumps(value, indent=2, sort_keys=True), True
    return str(value), False


def rows(data, skip=_STRUCTURAL):
    """Key/value rows for a resource dict, identity fields first."""
    if not data:
        return []
    keys = [k for k in _FIRST if k in data]
    keys += sorted(k for k in data if k not in _FIRST and k not in skip)
    out = []
    for key in keys:
        text, pre = fmt(data[key], key)
        out.append({"key": key, "value": text, "pre": pre})
    return out


def section(sid, label, items, empty="Nothing to show."):
    return {"id": sid, "label": label, "items": items, "empty": empty}


def item(rows_, heading=None):
    return {"heading": heading, "rows": rows_}


def node(kind, kind_label, data, title, subtitle="", facts=(), sections=(), links=()):
    op, prov = data.get("operating_status"), data.get("provisioning_status")
    dom_id = f"{kind}-{data['id']}"
    for s in sections:
        s["dom_id"] = f"{dom_id}--{s['id']}"
    return {
        "dom_id": dom_id,
        "kind": kind,
        "kind_label": kind_label,
        "title": title,
        "subtitle": subtitle,
        "operating_status": op,
        "provisioning_status": prov,
        "status": status_class(op, prov),
        "admin_down": data.get("admin_state_up") is False,
        "facts": [{"key": k, "value": fmt(v)[0]} for k, v in facts],
        "sections": list(sections),
        "links": list(links),
        "expand": None,
        "member_dots": [],
    }


def _label(data, fallback):
    return data.get("name") or fallback


def _stats_section(stats):
    if stats is None:
        return section("stats", "Statistics", [], empty="Statistics unavailable.")
    return section("stats", "Statistics", [item(rows(stats, skip=set()))])


# Nova power_state integers (OS-EXT-STS:power_state).
POWER_STATES = {0: "NOSTATE", 1: "RUNNING", 3: "PAUSED", 4: "SHUTDOWN", 6: "CRASHED", 7: "SUSPENDED"}


def _addresses(server):
    """``{"net": [{"addr": ..., "OS-EXT-IPS:type": ...}]}`` → ``net: 10.0.0.5, 203.0.113.4 (floating)``."""
    out = []
    for net, addrs in sorted((server.get("addresses") or {}).items()):
        ips = [a.get("addr", "?") + (" (floating)" if a.get("OS-EXT-IPS:type") == "floating" else "")
               for a in addrs]
        out.append(f"{net}: {', '.join(ips)}")
    return "\n".join(out) or None


def instance_summary(server):
    """Curated rows for the fields operators usually check first."""
    flavor = server.get("flavor") or {}
    image = server.get("image")
    image = (image.get("id") if isinstance(image, dict) else image) or "boot from volume"
    fault = server.get("fault") or {}
    power = server.get("OS-EXT-STS:power_state")
    picks = [
        ("name", server.get("name")),
        ("id", server.get("id")),
        ("status", server.get("status")),
        ("power state", POWER_STATES.get(power, power)),
        ("task state", server.get("OS-EXT-STS:task_state")),
        ("compute host", server.get("OS-EXT-SRV-ATTR:host") or server.get("compute_host")),
        ("hypervisor", server.get("OS-EXT-SRV-ATTR:hypervisor_hostname")),
        ("availability zone", server.get("OS-EXT-AZ:availability_zone")),
        ("flavor", flavor.get("original_name") or flavor.get("name") or flavor.get("id")),
        ("vCPUs / RAM", f"{flavor['vcpus']} / {flavor['ram']} MiB" if "vcpus" in flavor else None),
        ("image", image),
        ("addresses", _addresses(server)),
        ("security groups", ", ".join(sorted({g.get("name", "?") for g in server.get("security_groups") or []})) or None),
        ("key name", server.get("key_name")),
        ("project", server.get("tenant_id")),
        ("created", server.get("created")),
        ("launched", server.get("OS-SRV-USG:launched_at")),
        ("fault", f"{fault.get('code')}: {fault.get('message')}" if fault else None),
    ]
    out = []
    for key, value in picks:
        if value in (None, ""):
            continue
        text, pre = fmt(value, key)
        out.append({"key": key, "value": text, "pre": pre or "\n" in text})
    return out


def _member_backend(member, horizon_url):
    """Facts, sections and links describing the instance behind a member."""
    backend = member.get("backend")
    if backend is None:
        return [], [], []
    instances, ports = backend["instances"], backend["ports"]
    message = backend.get("error") or backend.get("note")

    if len(instances) == 1:
        srv = instances[0]
        fact = f"{srv.get('name') or srv['id']} ({srv.get('status')})"
    elif instances:
        fact = f"{len(instances)} candidates"
    else:
        fact = "lookup failed" if backend.get("error") else "not found"

    def note_item():
        return [item([{"key": "note", "value": message, "pre": False}])] if message else []

    def heading(srv):
        return f"{srv.get('name') or srv['id']} · {srv.get('status')}"

    sections = [
        section("instance", "Instance",
                note_item() + [item(instance_summary(srv), heading(srv)) for srv in instances],
                empty=message or "No instance found."),
        section("instance-raw", "Instance details",
                [item(rows(srv), heading(srv)) for srv in instances],
                empty=message or "No instance found."),
        section("port", f"Port{'s' if len(ports) > 1 else ''}",
                [item(rows(p), p.get("name") or p["id"]) for p in ports],
                empty=message or "No port found."),
    ]
    links = []
    if horizon_url:
        for srv in instances:
            label = "Horizon" if len(instances) == 1 else f"Horizon: {srv.get('name') or srv['id'][:8]}"
            links.append({"label": label, "href": f"{horizon_url.rstrip('/')}/project/instances/{srv['id']}/"})
    return [("Instance", fact)], sections, links


def build(topology, horizon_url=None):
    """Return the template context for one load balancer diagram.

    ``horizon_url`` (e.g. ``https://horizon.example.com/dashboard``) adds a
    link from each member to its instance in Horizon.
    """
    lb = topology["loadbalancer"]
    listeners = topology["listeners"]
    pools = {p["id"]: p for p in topology["pools"]}
    edges = []

    lb_node = node(
        "lb", "Load balancer", lb,
        title=_label(lb, lb["id"]),
        subtitle=lb.get("vip_address") or "",
        facts=[
            ("VIP", lb.get("vip_address")),
            ("Floating IP", ", ".join(f["floating_ip_address"] for f in topology["floating_ips"]) or None),
            ("Provider", lb.get("provider")),
            ("Listeners / pools", f"{len(listeners)} / {len(pools)}"),
        ],
        sections=[
            section("details", "Details", [item(rows(lb))]),
            _stats_section(topology.get("stats")),
            section("fips", f"Floating IPs ({len(topology['floating_ips'])})",
                    [item(rows(f), f.get("floating_ip_address")) for f in topology["floating_ips"]],
                    empty="No floating IP is associated with the VIP port."),
            section("amphorae", f"Amphorae ({len(topology['amphorae'])})",
                    [item(rows(a), f"{a.get('role') or 'amphora'} · {a.get('id')}")
                     for a in topology["amphorae"]],
                    empty="No amphorae visible (non-amphora provider or no admin rights)."),
        ],
    )

    # Order pools by first reference so listeners sit roughly above their pools.
    pool_order = []

    def ref_pool(pid):
        if pid and pid in pools and pid not in pool_order:
            pool_order.append(pid)

    listener_nodes = []
    for lst in listeners:
        policies = lst.get("l7policies") or []
        policy_items = []
        for pol in policies:
            target = pol.get("redirect_pool_id") or pol.get("redirect_url") or pol.get("redirect_prefix")
            policy_items.append(item(rows(pol), f"#{pol.get('position')} {_label(pol, pol['id'])} → {pol.get('action')}"
                                     + (f" ({pools[target]['name'] or target})" if target in pools else "")))
            for rule in pol.get("rules") or []:
                desc = f"{'NOT ' if rule.get('invert') else ''}{rule.get('type')}"
                if rule.get("key"):
                    desc += f"[{rule['key']}]"
                desc += f" {rule.get('compare_type')} '{rule.get('value')}'"
                policy_items.append(item(rows(rule), f"  rule: {desc}"))
        n = node(
            "listener", "Listener", lst,
            title=_label(lst, lst["id"]),
            subtitle=f"{lst.get('protocol')} :{lst.get('protocol_port')}",
            facts=[
                ("Protocol", lst.get("protocol")),
                ("Port", lst.get("protocol_port")),
                ("Connection limit", "unlimited" if lst.get("connection_limit") == -1 else lst.get("connection_limit")),
                ("L7 policies", len(policies)),
            ],
            sections=[
                section("details", "Details", [item(rows(lst))]),
                _stats_section(lst.get("stats")),
                section("l7", f"L7 policies ({len(policies)})", policy_items,
                        empty="No L7 policies; all traffic goes to the default pool."),
            ],
        )
        listener_nodes.append(n)
        edges.append({"from": lb_node["dom_id"], "to": n["dom_id"], "kind": "listener",
                      "status": n["status"], "label": n["subtitle"]})
        if lst.get("default_pool_id") in pools:
            ref_pool(lst["default_pool_id"])
            edges.append({"from": n["dom_id"], "to": f"pool-{lst['default_pool_id']}",
                          "kind": "default", "label": "default pool"})
        for pol in policies:
            if pol.get("redirect_pool_id") in pools:
                ref_pool(pol["redirect_pool_id"])
                edges.append({"from": n["dom_id"], "to": f"pool-{pol['redirect_pool_id']}",
                              "kind": "l7", "label": f"L7 {pol.get('action')}: {_label(pol, pol['id'])}"})

    referenced = set(pool_order)
    for pid in pools:
        ref_pool(pid)

    pool_nodes, groups = [], []
    for pid in pool_order:
        pool = pools[pid]
        members = pool.get("members") or []
        online = sum(1 for m in members if m.get("operating_status") == "ONLINE")
        hm = pool.get("healthmonitor")
        sp = pool.get("session_persistence") or {}
        pn = node(
            "pool", "Pool", pool,
            title=_label(pool, pool["id"]),
            subtitle=f"{pool.get('protocol')} · {pool.get('lb_algorithm')}",
            facts=[
                ("Algorithm", pool.get("lb_algorithm")),
                ("Persistence", sp.get("type")),
                ("Members online", f"{online} / {len(members)}"),
                ("Health monitor", hm.get("type") if hm else "none"),
            ],
            sections=[section("details", "Details", [item(rows(pool))])],
        )
        pn["unattached"] = pid not in referenced
        pool_nodes.append(pn)
        if pid not in referenced:
            edges.append({"from": lb_node["dom_id"], "to": pn["dom_id"], "kind": "direct",
                          "label": "pool not used by any listener"})

        hm_node = None
        if hm:
            detail = f"{hm.get('type')} every {hm.get('delay')}s, timeout {hm.get('timeout')}s"
            if hm.get("type") in ("HTTP", "HTTPS"):
                detail = f"{hm.get('http_method')} {hm.get('url_path')} → {hm.get('expected_codes')}"
            hm_node = node(
                "hm", "Health monitor", hm,
                title=_label(hm, hm.get("type")),
                subtitle=detail,
                facts=[
                    ("Type", hm.get("type")),
                    ("Delay / timeout", f"{hm.get('delay')}s / {hm.get('timeout')}s"),
                    ("Retries up / down", f"{hm.get('max_retries')} / {hm.get('max_retries_down')}"),
                ],
                sections=[section("details", "Details", [item(rows(hm))])],
            )
            edges.append({"from": pn["dom_id"], "to": hm_node["dom_id"], "kind": "monitor",
                          "status": hm_node["status"], "label": "health monitor"})

        member_nodes = []
        for m in members:
            inst_facts, inst_sections, inst_links = _member_backend(m, horizon_url)
            mn = node(
                "member", "Member", m,
                title=_label(m, m.get("address")),
                subtitle=f"{m.get('address')}:{m.get('protocol_port')}",
                facts=[
                    ("Address", f"{m.get('address')}:{m.get('protocol_port')}"),
                    ("Weight", m.get("weight")),
                    ("Backup", m.get("backup")),
                    *inst_facts,
                ],
                sections=[section("details", "Details", [item(rows(m))]), *inst_sections],
                links=inst_links,
            )
            member_nodes.append(mn)
            edges.append({"from": pn["dom_id"], "to": mn["dom_id"], "kind": "member",
                          "status": mn["status"], "label": mn["subtitle"]})

        # Members are drawn only once their pool is selected, so the pool card
        # carries the expander and a dot per member to keep failures visible.
        children_id = f"{pn['dom_id']}--children"
        pn["expand"] = {"target": children_id, "label": f"Members ({len(member_nodes)})"}
        pn["member_dots"] = [
            {"status": mn["status"], "label": f"{mn['title']}: {mn['operating_status'] or 'unknown'}"}
            for mn in member_nodes
        ]
        groups.append({"pool": pn, "healthmonitor": hm_node, "members": member_nodes,
                       "children_id": children_id})

    return {
        "id": lb["id"],
        "match": topology.get("match") or {},
        "warnings": topology.get("warnings") or [],
        "lb": lb_node,
        "listeners": listener_nodes,
        "pools": pool_nodes,
        "groups": groups,
        "edges": edges,
    }
