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

"""Collect an instance's network, storage and placement through the OpenStack SDK.

Every resource is a plain dict with OpenStack API key names (see
:func:`osviz.client.to_plain`). ``search()`` returns candidate instances::

    [{"id", "name", "status", "project_id", "project_name", "created", "hypervisor"}]

and ``topology()`` the whole picture for one of them::

    {
        "server": {...},                       # Nova server, secrets removed
        "project": {"id", "name"},
        "image": {"id", "name"} | None,
        "hypervisor": {...} | None,            # Nova hypervisor (admin only)
        "baremetal": {"node", "inventory"} | None,  # the Ironic node, when on bare metal
        "aggregates": ["name", ...],           # host aggregates of its compute host
        "ports": [{..., "floating_ips": [...]}],
        "networks": [{..., "subnets": [...], "dhcp_ports": [...], "dhcp_agents": [...] | None}],
        "routers": [{..., "interfaces": [{"port_id", "network_id", "subnet_id", "ip_address"}],
                     "l3_agents": [...] | None, "gateway_ports": [...]}],
        "security_groups": [{..., "security_group_rules": [...]}],
        "volumes": [{...}],                    # Cinder volumes, or {"id", "error"}
        "networks_by_id": {"<id>": "<name>"},  # names for router gateways and rule remotes
        "security_group_names": {"<id>": "<name>"},
        "warnings": ["...", ...],
    }

Anything beyond the server and its ports is optional: when a call fails (often
for lack of admin rights) the topology carries a warning instead.
"""

import logging
import re

from osviz.client import Backend, to_plain
from osviz.ironic import node_of

log = logging.getLogger(__name__)

# Server fields that may hold secrets or only matter when creating a server
# (as in the Octavia tool). They never reach the UI or the JSON API.
SERVER_HIDDEN = frozenset({
    "OS-EXT-SRV-ATTR:user_data", "adminPass", "personality", "flavorRef", "imageRef",
    "min_count", "max_count", "networks", "block_device_mapping_v2", "links",
})
# Neutron device_owner values of a router's ports on a tenant network.
ROUTER_INTERFACE_OWNERS = (
    "network:router_interface",
    "network:router_interface_distributed",
    "network:ha_router_replicated_interface",
)
UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
# Nova removed the hypervisor usage fields in 2.88 (see the aggregates tool).
HYPERVISOR_MICROVERSION = "2.87"


def name_pattern(name):
    """An anchored Nova name filter matching ``name`` literally, ignoring case.

    Nova matches names as a database regular expression, which is
    case-sensitive or not depending on the database and its collation, so
    each cased letter becomes a class (``[wW]``). Only regex metacharacters
    are escaped (``re.escape`` would also escape ``-``).
    """
    out = []
    for c in name:
        lo, up = c.lower(), c.upper()
        if len(lo) == len(up) == 1 and lo != up:
            out.append(f"[{lo}{up}]")
        elif c in ".^$*+?()[]{}|\\":
            out.append("\\" + c)
        else:
            out.append(c)
    return "^" + "".join(out) + "$"


def _is_not_found(exc):
    return type(exc).__name__ in ("NotFoundException", "ResourceNotFound")


def _is_forbidden(exc):
    return type(exc).__name__ == "ForbiddenException" or getattr(exc, "status_code", None) == 403


class InstanceBackend(Backend):
    """Queries Nova, Neutron, Cinder, Glance and Keystone over the shared connection."""

    # -- search -------------------------------------------------------------

    def search(self, query):
        """Instances whose ID or name is ``query``.

        A UUID is looked up directly. Names are matched ignoring case, in
        every project when the credential may list them (otherwise in its own
        project); exact matches are listed first.
        """
        compute = self.conn.compute
        found = []
        with self.timed(query, lambda: f"{len(found)} instance(s)"):
            if UUID_RE.match(query):
                try:
                    found.append(compute.get_server(query))
                except Exception as exc:  # noqa: BLE001
                    if not _is_not_found(exc):
                        raise
            if not found:
                pattern = name_pattern(query)
                try:
                    servers = list(compute.servers(all_projects=True, name=pattern))
                except Exception as exc:  # noqa: BLE001
                    if not _is_forbidden(exc):
                        raise
                    log.info("Listing servers in all projects is not allowed; searching own project")
                    servers = list(compute.servers(name=pattern))
                found = sorted((s for s in servers if (s.name or "").lower() == query.lower()),
                               key=lambda s: s.name != query)
            projects = {}
            return [self._candidate(to_plain(s), projects) for s in found]

    def _candidate(self, server, projects):
        pid = server.get("tenant_id")
        return {
            "id": server.get("id"),
            "name": server.get("name"),
            "status": server.get("status"),
            "project_id": pid,
            "project_name": self.project_name(pid, projects),
            "created": server.get("created"),
            "hypervisor": server.get("OS-EXT-SRV-ATTR:hypervisor_hostname"),
            "baremetal_node": node_of(server),
            "addresses": sorted(a.get("addr") for net in (server.get("addresses") or {}).values()
                                for a in net if a.get("addr")),
        }

    def project_name(self, project_id, cache):
        """The project's name, or None if Keystone won't tell us."""
        if not project_id:
            return None
        if project_id not in cache:
            try:
                cache[project_id] = self.conn.identity.get_project(project_id).name
            except Exception as exc:  # noqa: BLE001 - reading projects needs a reader/admin role
                log.info("Project %s name unavailable: %s", project_id, exc)
                cache[project_id] = None
        return cache[project_id]

    # -- topology -----------------------------------------------------------

    def topology(self, server_id):
        compute, net = self.conn.compute, self.conn.network
        warnings, warned = [], set()

        def optional(label, fn, default=None):
            # Each kind of failure is reported once, however often it happens.
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001 - the SDK raises many types
                log.info("%s unavailable for %s: %s", label, server_id, exc)
                if label not in warned:
                    warned.add(label)
                    warnings.append(f"{label} unavailable: {exc}")
                return default

        result = {}
        with self.timed(server_id, lambda: (
                f"{len(result.get('ports', []))} port(s), {len(result.get('routers', []))} router(s), "
                f"{len(result.get('volumes', []))} volume(s)")):
            server = {k: v for k, v in to_plain(compute.get_server(server_id)).items()
                      if k not in SERVER_HIDDEN}
            result["server"] = server
            pid = server.get("tenant_id")
            result["project"] = {"id": pid, "name": self.project_name(pid, {})}
            result["image"] = self._image(server, optional)
            result["hypervisor"], result["aggregates"] = self._hypervisor(server, optional)
            result["baremetal"] = self._baremetal(server, result["hypervisor"], optional)

            ports = [to_plain(p) for p in net.ports(device_id=server_id)]
            ports.sort(key=lambda p: (p.get("network_id") or "", p.get("id")))
            for port in ports:
                port["floating_ips"] = optional(
                    "Floating IPs", lambda pid=port["id"]: [to_plain(f) for f in net.ips(port_id=pid)], [])
            result["ports"] = ports

            networks, routers = [], {}
            for network_id in dict.fromkeys(p.get("network_id") for p in ports if p.get("network_id")):
                networks.append(self._network(network_id, optional))
                self._find_routers(network_id, routers, optional)
            result["networks"] = networks
            result["routers"] = [self._router(rid, ifaces, optional) for rid, ifaces in routers.items()]

            sg_ids = list(dict.fromkeys(sg for p in ports for sg in p.get("security_groups") or []))
            groups = [optional("Security groups", lambda sid=sg: to_plain(net.get_security_group(sid)))
                      for sg in sg_ids]
            result["security_groups"] = [g for g in groups if g]

            result["volumes"] = [self._volume(v.get("id"), optional)
                                 for v in server.get("os-extended-volumes:volumes_attached") or []]

            # Names for ids that cards mention but don't otherwise show.
            names = {n["id"]: n.get("name") for n in networks}
            for router in result["routers"]:
                gw = (router.get("external_gateway_info") or {}).get("network_id")
                if gw and gw not in names:
                    names[gw] = optional("Router gateway network names",
                                         lambda gw=gw: net.get_network(gw).name)
            result["networks_by_id"] = names
            sg_names = {g["id"]: g.get("name") for g in result["security_groups"]}
            for g in result["security_groups"]:
                for rule in g.get("security_group_rules") or []:
                    remote = rule.get("remote_group_id")
                    if remote and remote not in sg_names:
                        sg_names[remote] = optional(
                            "Remote security group names",
                            lambda remote=remote: net.get_security_group(remote).name)
            result["security_group_names"] = sg_names
        result["warnings"] = warnings
        return result

    def _image(self, server, optional):
        image = server.get("image")
        image_id = image.get("id") if isinstance(image, dict) else None
        if not image_id:
            return None  # booted from a volume
        name = optional("Image details", lambda: self.conn.image.get_image(image_id).name)
        return {"id": image_id, "name": name}

    def _hypervisor(self, server, optional):
        """``(hypervisor dict or None, [aggregate names])`` for the server's host."""
        hostname = server.get("OS-EXT-SRV-ATTR:hypervisor_hostname")
        host = server.get("OS-EXT-SRV-ATTR:host")
        if not hostname:
            return None, []  # not scheduled, or hidden from non-admin users
        compute = self.conn.compute

        def find():
            from openstack import utils

            query = {"details": True, "hypervisor_hostname_pattern": hostname}
            microversion = utils.maximum_supported_microversion(compute, HYPERVISOR_MICROVERSION)
            if microversion:
                query["microversion"] = microversion
            matches = [to_plain(h) for h in compute.hypervisors(**query)]
            return next((h for h in matches if h.get("hypervisor_hostname") == hostname), None)

        hypervisor = optional("Hypervisor details", find)
        aggregates = []
        if host:
            aggregates = optional(
                "Host aggregates",
                lambda: sorted(a.name for a in compute.aggregates() if host in (a.hosts or [])), [])
        return hypervisor, aggregates

    def _baremetal(self, server, hypervisor, optional):
        """``{"node", "inventory"}`` for an instance on an Ironic node, else None.

        The inventory (the machine's make, model and serial number from inspection) is
        optional and often absent, so its failure is not a warning.
        """
        from baremetal_viz.backend import sanitise

        node_id = node_of(server, (hypervisor or {}).get("hypervisor_type"))
        if not node_id:
            return None
        bm = self.conn.baremetal
        node = optional("Bare metal node (Ironic)", lambda: sanitise(to_plain(bm.get_node(node_id))))
        inventory = None
        if node:
            try:
                inventory = sanitise((bm.get_node_inventory(node_id) or {}).get("inventory")) or None
            except Exception as exc:  # noqa: BLE001 - not inspected, or an older Ironic
                log.info("No inventory for node %s: %s", node_id, exc)
        return {"node": node or {"uuid": node_id}, "inventory": inventory}

    def _network(self, network_id, optional):
        net = self.conn.network
        network = optional("Network details", lambda: to_plain(net.get_network(network_id)))
        network = network or {"id": network_id, "name": None}
        network["subnets"] = optional(
            "Subnets", lambda: sorted((to_plain(s) for s in net.subnets(network_id=network_id)),
                                      key=lambda s: s.get("cidr") or ""), [])
        # DHCP: Neutron DHCP agent ports (binding:host_id is the agent's node) and the
        # agents scheduled to the network. Both are usually admin-only; OVN has neither.
        network["dhcp_ports"] = optional(
            "DHCP ports", lambda: [to_plain(p) for p in net.ports(network_id=network_id,
                                                                   device_owner="network:dhcp")], [])
        network["dhcp_agents"] = optional(
            "DHCP agents (admin only)",
            lambda: [to_plain(a) for a in net.network_hosting_dhcp_agents(network_id)])
        return network

    def _find_routers(self, network_id, routers, optional):
        """Add ``router id -> [interfaces]`` for routers with a port on the network."""
        net = self.conn.network
        for owner in ROUTER_INTERFACE_OWNERS:
            ports = optional("Router interfaces",
                             lambda owner=owner: list(net.ports(network_id=network_id, device_owner=owner)), [])
            for port in ports:
                if not port.device_id:
                    continue
                ifaces = routers.setdefault(port.device_id, [])
                for ip in port.fixed_ips or []:
                    ifaces.append({"port_id": port.id, "network_id": network_id, "owner": owner,
                                   "subnet_id": ip.get("subnet_id"), "ip_address": ip.get("ip_address")})

    def _router(self, router_id, interfaces, optional):
        net = self.conn.network
        router = optional("Router details", lambda: to_plain(net.get_router(router_id)))
        router = router or {"id": router_id, "name": None}
        router["interfaces"] = interfaces
        # Where the router runs: its L3 agents (ML2/OVS), or for OVN the chassis
        # bound to its gateway port.
        router["l3_agents"] = optional(
            "L3 agents (admin only)", lambda: [to_plain(a) for a in net.routers_hosting_l3_agents(router_id)])
        router["gateway_ports"] = optional(
            "Router gateway ports",
            lambda: [to_plain(p) for p in net.ports(device_id=router_id, device_owner="network:router_gateway")],
            [])
        return router

    def _volume(self, volume_id, optional):
        volume = optional("Volume details", lambda: to_plain(self.conn.block_storage.get_volume(volume_id)))
        return volume or {"id": volume_id, "error": True}
