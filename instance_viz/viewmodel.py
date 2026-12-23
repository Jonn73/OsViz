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

"""Turn an instance topology into diagram tiers, cards, popups and edges.

Cards carry little on screen (kind, title, one subtitle line, badges and
chips); everything else goes into the card's popup, shown in the side panel on click. Chips
(DHCP and L3 hosts, floating IPs, aggregates) can have popups of their own.
Popups are ``{"id", "kind", "title", "cli", "sections": [...]}`` where a section has
``rows`` (key/value), ``table`` (``{"head", "rows"}``), ``text``, or ``raw``
(every field, collapsed). ``cli`` lists the ``openstack`` commands that show
the same details, and rows whose value is an identifier carry it as ``copy_text``;
the panel gives both copy-to-clipboard buttons.
"""

import itertools

from osviz import display
from osviz.display import cli, fmt, identifier as _identifier

SERVER_STATUS = {
    "ACTIVE": "ok", "ERROR": "bad", "DELETED": "off", "SOFT_DELETED": "off",
    "SHUTOFF": "off", "SUSPENDED": "off", "PAUSED": "off", "SHELVED": "off", "SHELVED_OFFLOADED": "off",
    "BUILD": "pending", "REBUILD": "pending", "REBOOT": "pending", "HARD_REBOOT": "pending",
    "RESIZE": "pending", "VERIFY_RESIZE": "warn", "REVERT_RESIZE": "pending", "MIGRATING": "pending",
    "PASSWORD": "pending", "RESCUE": "warn", "UNKNOWN": "bad",
}
NEUTRON_STATUS = {"ACTIVE": "ok", "DOWN": "bad", "ERROR": "bad", "BUILD": "pending"}
VOLUME_STATUS = {"in-use": "ok", "available": "ok", "error": "bad", "error_deleting": "bad",
                 "error_extending": "bad", "error_restoring": "bad", "error_backing-up": "bad"}
# Nova power_state integers (OS-EXT-STS:power_state).
POWER_STATES = {0: "NOSTATE", 1: "RUNNING", 3: "PAUSED", 4: "SHUTDOWN", 6: "CRASHED", 7: "SUSPENDED"}
MAX_HOST_CHIPS = 6  # more L3/DHCP hosts than this are summarised in a "+N" chip


def _status(mapping, value, default="info"):
    if not value:
        return default
    return mapping.get(value) or mapping.get(str(value).upper()) or default


# Row keys whose value is a resource ID (or host name) worth a copy button.
COPY_KEYS = frozenset({"id", "port", "router", "user", "project", "subnet pool", "segment",
                       "flavor", "hostname", "host", "compute host", "bound host", "libvirt name"})


def _rows(pairs):
    """Key/value rows from ``(key, value)`` or ``(key, value, copy)`` tuples, leaving out empty values.

    ``copy`` is the text for the row's copy button; by default the value itself
    when the key is in COPY_KEYS and the value is a single token.
    """
    out = []
    for key, value, *copy in pairs:
        if value in (None, "", [], {}):
            continue
        text, pre = fmt(value, key)
        copy = _identifier(copy[0]) if copy else _identifier(value) if key in COPY_KEYS else None
        out.append({"key": key, "value": text, "pre": pre or "\n" in text, "copy_text": copy})
    return out


def _console_row(section, server_id):
    """Give the section's ``id`` row a console icon (``console_id``, osviz/_console.html)."""
    for row in (section or {}).get("rows", []):
        if row["key"] == "id":
            row["console_id"] = server_id
    return section


def _short(uuid):
    return (uuid or "?")[:8]


class _Builder:
    def __init__(self, topology, horizon_url):
        self.t = topology
        self.horizon = horizon_url.rstrip("/") if horizon_url else None
        self.pops = []       # every popup, rendered once as a hidden template
        self.edges = []
        self._ids = itertools.count(1)
        self.net_names = dict(topology.get("networks_by_id") or {})
        self.subnet_names = {s["id"]: s.get("name") or s.get("cidr")
                             for n in topology.get("networks") or [] for s in n.get("subnets") or []}
        self.sg_names = dict(topology.get("security_group_names") or {})

    # -- building blocks ------------------------------------------------------

    def pop(self, kind, title, *sections, cli=()):
        """A popup; ``cli`` lists commands (from :func:`cli`) that show the same details."""
        pop = {"id": f"pop-{next(self._ids)}", "kind": kind, "title": title,
               "cli": [c for c in cli if c], "sections": [s for s in sections if s], "links": []}
        self.pops.append(pop)
        return pop["id"]

    @staticmethod
    def rows_section(title, pairs):
        rows = _rows(pairs)
        return {"title": title, "rows": rows} if rows else None

    @staticmethod
    def table_section(title, head, rows, empty=None):
        if not rows and not empty:
            return None
        return {"title": title, "table": {"head": head, "rows": rows}, "empty": empty}

    @staticmethod
    def raw_section(data, skip=()):
        rows = display.rows(data, skip=frozenset(skip))  # IDs (id, network_id, ...) carry copy_text
        return {"title": "All fields", "raw": rows} if rows else None

    @staticmethod
    def text_section(title, text):
        return {"title": title, "text": text}

    def chip(self, text, status="info", pop=None, title=None):
        return {"text": text, "status": status, "pop_id": pop, "title": title}

    def horizon_link(self, path, label="Open in Horizon"):
        return [{"label": label, "href": f"{self.horizon}/{path}"}] if self.horizon else []

    def node(self, kind, kind_label, rid, title, sub="", status="info", badges=(), chips=(), pop=None,
             links=(), dim=False):
        if pop and links:  # links live in the popup, not on the card
            next(p for p in self.pops if p["id"] == pop)["links"] = list(links)
        return {"dom_id": f"{kind}-{rid}", "kind": kind, "kind_label": kind_label, "title": title or "—",
                "sub": sub, "status": status, "badges": list(badges), "chips": list(chips), "pop_id": pop,
                "links": list(links), "dim": dim}

    def edge(self, src, dst, kind, label="", status=None):
        self.edges.append({"from": src, "to": dst, "kind": kind, "label": label, "status": status})

    def host_chips(self, hosts):
        """Chips for ``[(text, status, pop)]``, with any beyond MAX_HOST_CHIPS folded into one."""
        chips = [self.chip(text, status, pop) for text, status, pop in hosts[:MAX_HOST_CHIPS]]
        rest = hosts[MAX_HOST_CHIPS:]
        if rest:
            more = self.pop("Hosts", f"{len(rest)} more", self.table_section(
                "Hosts", ["Host"], [[text] for text, _, _ in rest]))
            chips.append(self.chip(f"+{len(rest)} more", "info", more))
        return chips

    # -- instance -------------------------------------------------------------

    def instance(self):
        s = self.t["server"]
        flavor = s.get("flavor") or {}
        image = self.t.get("image")
        project = self.t.get("project") or {}
        fault = s.get("fault") or {}
        power = s.get("OS-EXT-STS:power_state")
        flavor_name = flavor.get("original_name") or flavor.get("name") or flavor.get("id")
        addresses = [[net, a.get("addr"), a.get("OS-EXT-IPS:type") or "", a.get("OS-EXT-IPS-MAC:mac_addr") or ""]
                     for net, addrs in sorted((s.get("addresses") or {}).items()) for a in addrs]
        pop = self.pop(
            "Instance", s.get("name") or s["id"],
            _console_row(self.rows_section("Instance", [
                ("id", s.get("id")), ("status", s.get("status")),
                ("power state", POWER_STATES.get(power, power)),
                ("vm state", s.get("OS-EXT-STS:vm_state")), ("task state", s.get("OS-EXT-STS:task_state")),
                ("project", f"{project.get('name')} ({project.get('id')})" if project.get("name")
                 else project.get("id"), project.get("id")),
                ("user", s.get("user_id")),
                ("availability zone", s.get("OS-EXT-AZ:availability_zone")),
                ("compute host", s.get("OS-EXT-SRV-ATTR:host")),
                ("libvirt name", s.get("OS-EXT-SRV-ATTR:instance_name")),
                ("key name", s.get("key_name")),
                ("created", s.get("created")), ("launched", s.get("OS-SRV-USG:launched_at")),
                ("updated", s.get("updated")),
                ("locked", s.get("locked") or None),
                ("fault", f"{fault.get('code')}: {fault.get('message')}" if fault else None),
            ]), s.get("id")),
            self.table_section("Addresses", ["Network", "Address", "Type", "MAC"], addresses),
            self.raw_section(s, skip=("flavor", "addresses", "security_groups")),
            cli=[cli("server", "show", s["id"])],
        )
        chips = []
        if flavor_name:
            ram = flavor.get("ram")
            chips.append(self.chip(flavor_name, "info", self.pop(
                "Flavor", flavor_name,
                self.rows_section("Flavor", [
                    ("vCPUs", flavor.get("vcpus")), ("RAM", f"{ram} MiB" if ram is not None else None),
                    ("disk", f"{flavor['disk']} GiB" if flavor.get("disk") is not None else None),
                    ("ephemeral", f"{flavor['ephemeral']} GiB" if flavor.get("ephemeral") else None),
                    ("swap", f"{flavor['swap']} MiB" if flavor.get("swap") else None),
                    ("id", flavor.get("id")),
                ]),
                self.rows_section("Extra specs", sorted((flavor.get("extra_specs") or {}).items())),
                cli=[cli("flavor", "show", flavor.get("id") or flavor_name)],
            ), title="Flavor"))
        if image:
            chips.append(self.chip(image.get("name") or f"image {_short(image['id'])}", "info", self.pop(
                "Image", image.get("name") or image["id"],
                self.rows_section("Image", [("name", image.get("name")), ("id", image["id"])]),
                cli=[cli("image", "show", image["id"])]), title="Image"))
        else:
            chips.append(self.chip("boot from volume", "info", title="Image"))
        status = s.get("status")
        badges = [{"text": status or "?", "status": _status(SERVER_STATUS, status)}]
        task = s.get("OS-EXT-STS:task_state")
        if task:
            badges.append({"text": task, "status": "pending"})
        return self.node("instance", "Instance", s["id"], s.get("name"), s["id"],
                         _status(SERVER_STATUS, status), badges, chips, pop,
                         self.horizon_link(f"project/instances/{s['id']}/"))

    # -- ports ----------------------------------------------------------------

    def port(self, p):
        ips = [ip.get("ip_address") for ip in p.get("fixed_ips") or [] if ip.get("ip_address")]
        title = ips[0] if ips else (p.get("name") or _short(p["id"]))
        if len(ips) > 1:
            title += f" +{len(ips) - 1}"
        chips = []
        for fip in p.get("floating_ips") or []:
            chips.append(self.chip(f"FIP {fip.get('floating_ip_address')}",
                                   _status(NEUTRON_STATUS, fip.get("status")), self.pop(
                "Floating IP", fip.get("floating_ip_address"),
                self.rows_section("Floating IP", [
                    ("address", fip.get("floating_ip_address")), ("fixed address", fip.get("fixed_ip_address")),
                    ("status", fip.get("status")),
                    ("network", self._net(fip.get("floating_network_id")), fip.get("floating_network_id")),
                    ("router", fip.get("router_id")), ("id", fip.get("id")),
                    ("dns", ".".join(x for x in (fip.get("dns_name"), fip.get("dns_domain")) if x) or None),
                ]), cli=[cli("floating", "ip", "show", fip.get("id") or fip.get("floating_ip_address"))])))
        if p.get("port_security_enabled") is False:
            chips.append(self.chip("port security off", "warn",
                                   title="Security groups and anti-spoofing are not applied to this port"))
        vnic = p.get("binding:vnic_type")
        if vnic and vnic != "normal":
            chips.append(self.chip(f"vnic {vnic}", "info"))
        fixed = [[ip.get("ip_address"), self.subnet_names.get(ip.get("subnet_id")) or ip.get("subnet_id")]
                 for ip in p.get("fixed_ips") or []]
        pairs = [[pair.get("ip_address"), pair.get("mac_address") or ""]
                 for pair in p.get("allowed_address_pairs") or []]
        pop = self.pop(
            "Port", p.get("name") or p["id"],
            self.rows_section("Port", [
                ("id", p.get("id")), ("name", p.get("name")), ("status", p.get("status")),
                ("admin state", "up" if p.get("admin_state_up") is not False else "down"),
                ("MAC", p.get("mac_address")), ("network", self._net(p.get("network_id")), p.get("network_id")),
                ("bound host", p.get("binding:host_id")), ("vif type", p.get("binding:vif_type")),
                ("vnic type", vnic), ("port security", p.get("port_security_enabled")),
                ("security groups", ", ".join(self.sg_names.get(g) or g for g in p.get("security_groups") or [])),
                ("DNS name", p.get("dns_name")), ("MTU", p.get("mtu")),
            ]),
            self.table_section("Fixed IPs", ["Address", "Subnet"], fixed),
            self.table_section("Allowed address pairs", ["Address", "MAC"], pairs),
            self.raw_section(p, skip=("floating_ips",)),
            cli=[cli("port", "show", p["id"])],
        )
        status = "off" if p.get("admin_state_up") is False else _status(NEUTRON_STATUS, p.get("status"))
        return self.node("port", "Port", p["id"], title, p.get("mac_address") or "", status,
                         [{"text": p.get("status") or "?", "status": status}], chips, pop)

    def _net(self, network_id):
        if not network_id:
            return None
        name = self.net_names.get(network_id)
        return f"{name} ({network_id})" if name else network_id

    # -- networks, subnets, DHCP ----------------------------------------------

    def network(self, n, used_subnets, router_subnets):
        subnets = n.get("subnets") or []
        shown = [s for s in subnets if s["id"] in used_subnets or s["id"] in router_subnets]
        others = [s for s in subnets if s not in shown]
        agents = n.get("dhcp_agents")
        agent_by_host = {a.get("host"): a for a in agents or []}

        chips = []
        if n.get("router:external"):
            chips.append(self.chip("external", "info"))
        if n.get("shared"):
            chips.append(self.chip("shared", "info"))
        ntype, seg = n.get("provider:network_type"), n.get("provider:segmentation_id")
        pop = self.pop(
            "Network", n.get("name") or n["id"],
            self.rows_section("Network", [
                ("id", n.get("id")), ("status", n.get("status")),
                ("admin state", "up" if n.get("admin_state_up") is not False else "down"),
                ("type", f"{ntype} {seg}" if ntype and seg is not None else ntype),
                ("physical network", n.get("provider:physical_network")),
                ("MTU", n.get("mtu")), ("external", n.get("router:external")), ("shared", n.get("shared")),
                ("port security", n.get("port_security_enabled")), ("project", n.get("project_id")),
                ("availability zones", n.get("availability_zones")),
                ("DHCP agents", None if agents is not None else "not visible (admin only)"),
            ]),
            self.table_section("DHCP agents", ["Host", "Alive", "Admin state"],
                               [[a.get("host"), "yes" if a.get("alive") is not False else "no",
                                 "up" if a.get("admin_state_up") is not False else "down"] for a in agents or []]),
            self.table_section("Other subnets (not used by this instance or a router)",
                               ["CIDR", "Name", "Gateway"],
                               [[s.get("cidr"), s.get("name") or "", s.get("gateway_ip") or ""] for s in others]),
            self.raw_section(n, skip=("subnets", "dhcp_ports", "dhcp_agents")),
            cli=[cli("network", "show", n["id"]), cli("network", "agent", "list", "--network", n["id"]),
                 cli("subnet", "list", "--network", n["id"])],
        )
        status = "off" if n.get("admin_state_up") is False else _status(NEUTRON_STATUS, n.get("status"))
        sub = " · ".join(x for x in (f"{ntype} {seg}" if ntype and seg is not None else ntype,
                                     f"{len(subnets)} subnet(s)") if x)
        node = self.node("network", "Network", n["id"], n.get("name") or _short(n["id"]), sub, status,
                         [{"text": n.get("status") or "?", "status": status}], chips, pop,
                         self.horizon_link(f"project/networks/{n['id']}/detail"))
        return {"network": node,
                "subnets": [self.subnet(s, n, agent_by_host, s["id"] not in used_subnets) for s in shown]}

    def subnet(self, s, network, agent_by_host, dim):
        ports = [p for p in network.get("dhcp_ports") or []
                 if any(ip.get("subnet_id") == s["id"] for ip in p.get("fixed_ips") or [])]
        hosts = []
        for p in ports:
            host = p.get("binding:host_id")
            agent = agent_by_host.get(host)
            ip = next((ip.get("ip_address") for ip in p.get("fixed_ips") or [] if ip.get("subnet_id") == s["id"]), None)
            pop = self.pop("DHCP port", host or p["id"], self.rows_section("DHCP port", [
                ("host", host or "not visible (admin only)"), ("address", ip), ("status", p.get("status")),
                ("port", p.get("id")), ("device", p.get("device_id"), p.get("device_id")),
            ]), self.rows_section("DHCP agent", self._agent_pairs(agent)) if agent else None,
                cli=[cli("port", "show", p["id"]), cli("network", "agent", "show", (agent or {}).get("id"))])
            status = self._agent_status(agent) if agent else _status(NEUTRON_STATUS, p.get("status"))
            hosts.append((f"DHCP {host or ip or _short(p['id'])}", status, pop))
        if not ports and s.get("enable_dhcp"):
            # No DHCP port on this subnet is visible, but the agents serve every DHCP subnet.
            hosts = [(f"DHCP {a.get('host')}", self._agent_status(a), self._agent_pop(a))
                     for a in network.get("dhcp_agents") or []]
        chips = self.host_chips(hosts)
        if not s.get("enable_dhcp"):
            chips.append(self.chip("DHCP off", "off"))
        elif not ports and not network.get("dhcp_agents"):
            chips.append(self.chip("DHCP: no agent", "info", self.pop(
                "DHCP", s.get("cidr"), self.text_section(
                    "No DHCP agent found",
                    "DHCP is enabled but no Neutron DHCP port or agent is visible. With OVN, DHCP is "
                    "answered by the instance's own compute node; otherwise listing agents needs admin."),
                cli=[cli("network", "agent", "list", "--network", network["id"])])))
        pools = [[p.get("start"), p.get("end")] for p in s.get("allocation_pools") or []]
        routes = [[r.get("destination"), r.get("nexthop")] for r in s.get("host_routes") or []]
        pop = self.pop(
            "Subnet", s.get("cidr") or s["id"],
            self.rows_section("Subnet", [
                ("name", s.get("name")), ("id", s.get("id")), ("CIDR", s.get("cidr")),
                ("IP version", s.get("ip_version")), ("gateway", s.get("gateway_ip")),
                ("DHCP", "enabled" if s.get("enable_dhcp") else "disabled"),
                ("DNS servers", s.get("dns_nameservers")),
                ("IPv6 RA mode", s.get("ipv6_ra_mode")), ("IPv6 address mode", s.get("ipv6_address_mode")),
                ("subnet pool", s.get("subnetpool_id")), ("segment", s.get("segment_id")),
                ("in use by this instance", "no" if dim else "yes"),
            ]),
            self.table_section("Allocation pools", ["Start", "End"], pools),
            self.table_section("Host routes", ["Destination", "Next hop"], routes),
            self.raw_section(s),
            cli=[cli("subnet", "show", s["id"])],
        )
        sub = " · ".join(x for x in (s.get("name"), f"gw {s['gateway_ip']}" if s.get("gateway_ip") else None) if x)
        return self.node("subnet", f"Subnet · IPv{s.get('ip_version') or '?'}", s["id"], s.get("cidr"), sub,
                         "ok", [], chips, pop, dim=dim)

    @staticmethod
    def _agent_status(agent):
        if not agent:
            return "info"
        if agent.get("alive") is False:
            return "bad"
        if agent.get("admin_state_up") is False:
            return "off"
        return "ok"

    @staticmethod
    def _agent_pairs(agent):
        config = agent.get("configurations") or {}
        return [("host", agent.get("host")), ("type", agent.get("agent_type")), ("binary", agent.get("binary")),
                ("alive", agent.get("alive")),
                ("admin state", "up" if agent.get("admin_state_up") is not False else "down"),
                ("HA state", agent.get("ha_state")), ("agent mode", config.get("agent_mode")),
                ("availability zone", agent.get("availability_zone")),
                ("last heartbeat", agent.get("heartbeat_timestamp")), ("id", agent.get("id"))]

    def _agent_pop(self, agent):
        return self.pop(agent.get("agent_type") or "Agent", agent.get("host"),
                        self.rows_section("Agent", self._agent_pairs(agent)),
                        cli=[cli("network", "agent", "show", agent.get("id"))])

    # -- routers --------------------------------------------------------------

    def router(self, r):
        gw = r.get("external_gateway_info") or {}
        gw_ips = [ip.get("ip_address") for ip in gw.get("external_fixed_ips") or []]
        gw_net = self.net_names.get(gw.get("network_id")) or _short(gw.get("network_id")) if gw else None
        hosts = []
        for a in r.get("l3_agents") or []:
            mode = (a.get("configurations") or {}).get("agent_mode")
            label = a.get("host") or "?"
            if a.get("ha_state"):
                label += f" · {a['ha_state']}"
            elif mode and mode != "legacy":
                label += f" · {mode}"
            status = self._agent_status(a)
            if status == "ok" and a.get("ha_state") == "standby":
                status = "info"
            hosts.append((label, status, self._agent_pop(a)))
        if not hosts:
            # OVN: the chassis hosting the router is the gateway port's binding host.
            for p in r.get("gateway_ports") or []:
                host = p.get("binding:host_id")
                if host:
                    hosts.append((f"{host} · gateway", _status(NEUTRON_STATUS, p.get("status")), self.pop(
                        "Gateway port", host, self.rows_section("Gateway port", [
                            ("host", host), ("status", p.get("status")), ("port", p.get("id")),
                            ("addresses", [ip.get("ip_address") for ip in p.get("fixed_ips") or []]),
                        ]), cli=[cli("port", "show", p.get("id"))])))
        chips = self.host_chips(hosts)
        if not hosts:
            chips.append(self.chip("host unknown", "info", self.pop("Router host", r.get("name") or r["id"],
                self.text_section("Where the router runs is not visible",
                                  "No L3 agent hosts this router and its gateway port has no bound host. "
                                  "Listing L3 agents and port bindings needs admin; a router with no "
                                  "gateway has no gateway port."),
                cli=[cli("network", "agent", "list", "--router", r["id"], "--long")])))
        badges = [{"text": r.get("status") or "?", "status": _status(NEUTRON_STATUS, r.get("status"))}]
        if r.get("ha"):
            badges.append({"text": "HA", "status": "info"})
        if r.get("distributed"):
            badges.append({"text": "DVR", "status": "info"})
        ifaces = [[self.net_names.get(i["network_id"]) or _short(i["network_id"]),
                   self.subnet_names.get(i.get("subnet_id")) or i.get("subnet_id") or "",
                   i.get("ip_address") or "", i.get("owner", "").removeprefix("network:")]
                  for i in r.get("interfaces") or []]
        routes = [[x.get("destination"), x.get("nexthop")] for x in r.get("routes") or []]
        pop = self.pop(
            "Router", r.get("name") or r["id"],
            self.rows_section("Router", [
                ("id", r.get("id")), ("status", r.get("status")),
                ("admin state", "up" if r.get("admin_state_up") is not False else "down"),
                ("HA", r.get("ha")), ("distributed", r.get("distributed")), ("project", r.get("project_id")),
                ("availability zones", r.get("availability_zones")), ("flavor", r.get("flavor_id")),
                ("L3 agents", None if r.get("l3_agents") is not None else "not visible (admin only)"),
            ]),
            self.rows_section("External gateway", [
                ("network", self._net(gw.get("network_id")), gw.get("network_id")), ("addresses", gw_ips),
                ("SNAT", gw.get("enable_snat")),
            ]) if gw else self.text_section("External gateway", "None: this router has no gateway."),
            self.table_section("Interfaces on the instance's networks",
                               ["Network", "Subnet", "Address", "Kind"], ifaces),
            self.table_section("Static routes", ["Destination", "Next hop"], routes),
            self.raw_section(r, skip=("interfaces", "l3_agents", "gateway_ports", "external_gateway_info")),
            cli=[cli("router", "show", r["id"]), cli("network", "agent", "list", "--router", r["id"], "--long"),
                 cli("port", "list", "--router", r["id"], "--long")],
        )
        sub = f"gw {gw_net} {', '.join(gw_ips)}".strip() if gw else "no external gateway"
        status = "off" if r.get("admin_state_up") is False else _status(NEUTRON_STATUS, r.get("status"))
        return self.node("router", "Router", r["id"], r.get("name") or _short(r["id"]), sub, status,
                         badges, chips, pop, self.horizon_link(f"project/routers/{r['id']}/"))

    # -- security groups --------------------------------------------------------

    def security_group(self, g, ports):
        rules = sorted(g.get("security_group_rules") or [],
                       key=lambda x: (x.get("direction") or "", x.get("ethertype") or "",
                                      x.get("protocol") or "", x.get("port_range_min") or 0))
        rows = [[x.get("direction"), x.get("ethertype"), x.get("protocol") or "any", self._port_range(x),
                 self._remote(x), x.get("description") or ""] for x in rules]
        used_on = [p for p in ports if g["id"] in (p.get("security_groups") or [])]
        ips = [ip.get("ip_address") for p in used_on for ip in (p.get("fixed_ips") or [])[:1]]
        pop = self.pop(
            "Security group", g.get("name") or g["id"],
            self.rows_section("Security group", [
                ("id", g.get("id")), ("description", g.get("description")), ("project", g.get("project_id")),
                ("stateful", g.get("stateful")), ("on ports", ips),
            ]),
            self.table_section("Rules", ["Direction", "Ether", "Protocol", "Ports", "Remote", "Description"],
                               rows, empty="No rules: all traffic is blocked."),
            cli=[cli("security", "group", "show", g["id"]),
                 cli("security", "group", "rule", "list", g["id"], "--long")],
        )
        ingress = sum(1 for x in rules if x.get("direction") == "ingress")
        sub = f"{ingress} ingress · {len(rules) - ingress} egress rule(s)"
        return self.node("sg", "Security group", g["id"], g.get("name") or _short(g["id"]), sub, "info",
                         [], [], pop, self.horizon_link(f"project/security_groups/{g['id']}/"))

    @staticmethod
    def _port_range(rule):
        lo, hi = rule.get("port_range_min"), rule.get("port_range_max")
        if (rule.get("protocol") or "").lower() in ("icmp", "ipv6-icmp", "icmpv6", "1", "58"):
            if lo is None:
                return "any"
            return f"type {lo}" + (f" code {hi}" if hi is not None else "")
        if lo is None and hi is None:
            return "any"
        return str(lo) if lo == hi else f"{lo}-{hi}"

    def _remote(self, rule):
        if rule.get("remote_group_id"):
            name = self.sg_names.get(rule["remote_group_id"])
            return f"group {name or _short(rule['remote_group_id'])}"
        if rule.get("remote_address_group_id"):
            return f"address group {_short(rule['remote_address_group_id'])}"
        return rule.get("remote_ip_prefix") or ("0.0.0.0/0" if rule.get("ethertype") == "IPv4" else "::/0")

    # -- hypervisor and volumes -------------------------------------------------

    def baremetal(self):
        """The Ironic node an instance on bare metal runs on, in place of the hypervisor card."""
        from baremetal_viz.viewmodel import badges, bmc, hardware

        s = self.t["server"]
        node = self.t["baremetal"]["node"]
        inventory = self.t["baremetal"].get("inventory")
        uuid = node.get("uuid")
        controller = bmc(node, inventory)
        hw = hardware(node, inventory)
        serial = next((r["value"] for r in hw["rows"] if r["key"] == "serial number"), None)
        node_badges, status = badges(node) if node.get("provision_state") else ([], "info")
        chips = [self.chip(f"AZ {s['OS-EXT-AZ:availability_zone']}", "info")] if s.get(
            "OS-EXT-AZ:availability_zone") else []
        if controller and controller.get("host"):
            chips.append(self.chip(f"{controller['protocol']} {controller['host']}", "info",
                                   title="Management controller (BMC)"))
        pop = self.pop(
            "Bare metal node", node.get("name") or uuid,
            self.rows_section("Hardware", [
                ("machine", hw["title"]), ("serial number", serial, serial),
                *[(r["key"], r["value"]) for r in hw["rows"]
                  if r["key"] in ("CPU", "memory", "disks", "firmware (BIOS)")],
                ("hardware from", hw["source"]),
            ]),
            self.rows_section("Management controller (BMC)", [
                ("protocol", controller and controller["protocol"]),
                ("address", controller and controller["host"], controller and controller["host"]),
                ("web interface", controller and controller["web_url"]),
                ("username", controller and controller["username"]),
            ]) if controller else self.text_section("Management controller (BMC)", "Ironic has no BMC address."),
            self.rows_section("Ironic node", [
                ("id", uuid), ("name", node.get("name")),
                ("provision state", node.get("provision_state")), ("power state", node.get("power_state")),
                ("maintenance", node.get("maintenance_reason") or (node.get("maintenance") or None)),
                ("last error", node.get("last_error")),
                ("resource class", node.get("resource_class")), ("driver", node.get("driver")),
                ("conductor", node.get("conductor"), node.get("conductor")),
                ("compute host", s.get("OS-EXT-SRV-ATTR:host")),
                ("details", None if node.get("provision_state") else "unavailable (see the warnings)"),
            ]),
            cli=[cli("baremetal", "node", "show", uuid), cli("baremetal", "port", "list", "--node", uuid, "--long")],
        )
        popup = next(p for p in self.pops if p["id"] == pop)
        popup["baremetal_node"] = uuid
        if controller and controller.get("web_url"):
            popup["links"] = [{"label": "Open the BMC web interface", "href": controller["web_url"]}]
        sub = " · ".join(x for x in (hw["title"], serial and f"S/N {serial}") if x) or "bare metal"
        return self.node("baremetal", "Bare metal node", uuid, node.get("name") or uuid, sub, status,
                         node_badges[:3], chips, pop)

    def hypervisor(self):
        s = self.t["server"]
        if self.t.get("baremetal"):
            return self.baremetal()
        hv = self.t.get("hypervisor")
        hostname = s.get("OS-EXT-SRV-ATTR:hypervisor_hostname")
        host = s.get("OS-EXT-SRV-ATTR:host")
        chips = [self.chip(f"aggregate {a}", "info") for a in self.t.get("aggregates") or []]
        if s.get("OS-EXT-AZ:availability_zone"):
            chips.insert(0, self.chip(f"AZ {s['OS-EXT-AZ:availability_zone']}", "info"))
        if not hostname:
            pop = self.pop("Hypervisor", "Not visible", self.text_section(
                "Hypervisor not visible",
                "Nova only shows the hypervisor to admin users, and an instance that was never scheduled "
                "has none."))
            return self.node("hypervisor", "Hypervisor", "unknown", "Not visible", "needs admin", "info",
                             [], chips, pop)
        hv = hv or {}
        service = hv.get("service") or {}
        state, status = hv.get("state"), hv.get("status")
        cls = "bad" if state == "down" else "warn" if status == "disabled" else "ok" if state else "info"

        def used(u, t, unit=""):
            return f"{u} / {t}{unit}" if u is not None and t is not None else None

        pop = self.pop(
            "Hypervisor", hostname,
            self.rows_section("Hypervisor", [
                ("hostname", hostname), ("compute host", host or service.get("host")),
                ("state", state), ("status", status), ("disabled reason", service.get("disabled_reason")),
                ("type", " ".join(str(x) for x in (hv.get("hypervisor_type"), hv.get("hypervisor_version"))
                                  if x) or None),
                ("host IP", hv.get("host_ip")), ("running instances", hv.get("running_vms")),
                ("vCPUs used", used(hv.get("vcpus_used"), hv.get("vcpus"))),
                ("RAM used", used(hv.get("memory_mb_used"), hv.get("memory_mb"), " MiB")),
                ("disk used", used(hv.get("local_gb_used"), hv.get("local_gb"), " GiB")),
                ("aggregates", self.t.get("aggregates")),
                ("instance's libvirt name", s.get("OS-EXT-SRV-ATTR:instance_name")),
                ("details", None if self.t.get("hypervisor") else "unavailable"),
            ]),
            self.raw_section(hv, skip=("servers", "cpu_info")) if hv else None,
            cli=[cli("hypervisor", "show", hv.get("id") or hostname)],
        )
        badges = []
        if state:
            badges.append({"text": state, "status": "bad" if state == "down" else "ok"})
        if status:
            badges.append({"text": status, "status": "warn" if status == "disabled" else "ok"})
        return self.node("hypervisor", "Hypervisor", hv.get("id") or "host", hostname,
                         hv.get("host_ip") or (host if host != hostname else ""), cls, badges, chips, pop)

    def volume(self, v, attached):
        s = self.t["server"]
        if v.get("error"):
            pop = self.pop("Volume", v["id"], self.text_section(
                "Volume details unavailable", "Cinder did not return this volume (see the warnings)."),
                cli=[cli("volume", "show", v["id"])])
            return self.node("volume", "Volume", v["id"], _short(v["id"]), "details unavailable", "info",
                             [], [], pop)
        mine = next((a for a in v.get("attachments") or [] if a.get("server_id") == s["id"]), {})
        device = mine.get("device")
        root = device and device == s.get("OS-EXT-SRV-ATTR:root_device_name")
        chips = []
        if root or (str(v.get("bootable")).lower() == "true" and not s.get("image")):
            chips.append(self.chip("boot volume", "info"))
        if v.get("encrypted"):
            chips.append(self.chip("encrypted", "info"))
        if v.get("multiattach"):
            chips.append(self.chip("multi-attach", "info"))
        status = v.get("status")
        pop = self.pop(
            "Volume", v.get("name") or v["id"],
            self.rows_section("Volume", [
                ("id", v.get("id")), ("name", v.get("name")), ("status", status),
                ("size", f"{v['size']} GiB" if v.get("size") is not None else None),
                ("type", v.get("volume_type")), ("device", device),
                ("bootable", v.get("bootable")), ("encrypted", v.get("encrypted")),
                ("multi-attach", v.get("multiattach")),
                ("delete on termination", attached.get("delete_on_termination")),
                ("availability zone", v.get("availability_zone")),
                ("backend host", v.get("os-vol-host-attr:host")),
                ("attached on host", mine.get("host_name")),
                ("created", v.get("created_at")), ("description", v.get("description")),
            ]),
            self.raw_section(v, skip=("attachments", "links")),
            cli=[cli("volume", "show", v["id"])],
        )
        sub = " · ".join(x for x in (f"{v['size']} GiB" if v.get("size") is not None else None,
                                     v.get("volume_type"), device) if x)
        return self.node("volume", "Volume", v["id"], v.get("name") or _short(v["id"]), sub,
                         _status(VOLUME_STATUS, status, "pending"),
                         [{"text": status or "?", "status": _status(VOLUME_STATUS, status, "pending")}],
                         chips, pop, self.horizon_link(f"project/volumes/{v['id']}/"))

    # -- the whole diagram ------------------------------------------------------

    def build(self):
        t = self.t
        ports = t.get("ports") or []
        instance = self.instance()

        used_subnets = {ip.get("subnet_id") for p in ports for ip in p.get("fixed_ips") or []}
        router_subnets = {i.get("subnet_id") for r in t.get("routers") or [] for i in r.get("interfaces") or []}
        networks = [self.network(n, used_subnets, router_subnets) for n in t.get("networks") or []]
        shown_subnets = {s["dom_id"] for n in networks for s in n["subnets"]}
        net_dom = {n["network"]["dom_id"] for n in networks}

        routers = [self.router(r) for r in t.get("routers") or []]
        for r, node in zip(t.get("routers") or [], routers):
            for i in r.get("interfaces") or []:
                target = f"subnet-{i.get('subnet_id')}"
                if target not in shown_subnets:
                    target = f"network-{i['network_id']}"
                self.edge(node["dom_id"], target, "router", f"interface {i.get('ip_address') or ''}".strip())

        port_nodes = [self.port(p) for p in ports]
        for p, node in zip(ports, port_nodes):
            linked = False
            for ip in p.get("fixed_ips") or []:
                target = f"subnet-{ip.get('subnet_id')}"
                if target in shown_subnets:
                    self.edge(target, node["dom_id"], "port", ip.get("ip_address") or "")
                    linked = True
            if not linked and f"network-{p.get('network_id')}" in net_dom:
                self.edge(f"network-{p['network_id']}", node["dom_id"], "port")
            self.edge(node["dom_id"], instance["dom_id"], "iface", "interface", node["status"])

        groups = [self.security_group(g, ports) for g in t.get("security_groups") or []]
        for node in groups:
            self.edge(instance["dom_id"], node["dom_id"], "sg", "security group")
        # Nova names groups it applies even when the ports aren't visible.
        port_group_names = {g.get("name") for g in t.get("security_groups") or []}
        nova_only = sorted({g.get("name") for g in t["server"].get("security_groups") or []
                            if g.get("name") and g.get("name") not in port_group_names})

        hypervisor = self.hypervisor()
        self.edge(instance["dom_id"], hypervisor["dom_id"], "host", "runs on", hypervisor["status"])

        attached = {a.get("id"): a for a in t["server"].get("os-extended-volumes:volumes_attached") or []}
        volumes = [self.volume(v, attached.get(v["id"], {})) for v in t.get("volumes") or []]
        for node in volumes:
            self.edge(instance["dom_id"], node["dom_id"], "volume", "attached", node["status"])

        return {
            "id": t["server"]["id"],
            "baremetal_node": (t.get("baremetal") or {}).get("node", {}).get("uuid"),
            "instance": instance,
            "routers": routers,
            "networks": networks,
            "ports": port_nodes,
            "security_groups": groups,
            "nova_only_groups": nova_only,
            "hypervisor": hypervisor,
            "volumes": volumes,
            "pops": self.pops,
            "edges": self.edges,
            "warnings": list(t.get("warnings") or []),
            "project": t.get("project") or {},
        }


def build(topology, horizon_url=None):
    """The diagram view of a topology from :meth:`InstanceBackend.topology`."""
    return _Builder(topology, horizon_url).build()


def candidates(found):
    """Rows for the "which instance?" list, sorted by project then name."""
    return sorted(found, key=lambda c: ((c.get("project_name") or c.get("project_id") or "").lower(),
                                        (c.get("name") or "").lower(), c.get("id") or ""))
