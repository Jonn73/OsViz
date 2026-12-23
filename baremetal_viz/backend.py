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

"""Read Ironic bare metal nodes, and what surrounds them, through the OpenStack SDK.

``nodes()`` lists every node (``openstack baremetal node list --long``) and
``find(query)`` the nodes a search names: a node UUID or name, the UUID of
the instance on it, a MAC address of one of its ports, or its BMC address.
``node(node_id)`` gathers everything about one node::

    {
        "node": {...},                 # Ironic node (API names), secrets hidden
        "ports": [{..., "vif": {...} | None}],  # Ironic ports; vif = the Neutron port bound to it
        "port_groups": [{...}],
        "conductor": {...} | None,     # the conductor managing it
        "chassis": {...} | None,
        "inventory": {...} | None,     # hardware inventory from inspection
        "plugin_data": {...} | None,   # processed inspection data (LLDP, ...)
        "inventory_source": "ironic" | "inspector" | None,
        "firmware": [{...}] | None,    # firmware components (Ironic 1.86+)
        "bios": [{...}] | None,        # BIOS settings
        "volume_connectors": [...], "volume_targets": [...],
        "instance": {"id", "name", "status", "project_id", "project_name"} | None,
        "networks": {"<id>": "<name>"},
        "warnings": ["..."], "notes": ["..."],
    }

Only the node itself is required; everything else is optional and becomes a
warning (or, for the inventory, which many clouds never collect, a note).

Ironic already masks passwords in ``driver_info``; :func:`sanitise` also
hides any other field that looks like a secret, and the config drive (the
instance's user data).
"""

import ipaddress
import logging
import re

from osviz.client import Backend, to_plain
from osviz.ironic import UUID_RE

log = logging.getLogger(__name__)

HIDDEN = "(hidden)"
# Keys whose values never leave the backend (at any depth).
SECRET_RE = re.compile(r"pass(word|wd|phrase)?$|password|secret|token|private|credential|community|"
                       r"configdrive|user_data|key_contents|(^|_)key$|kg_key", re.I)
MAC_RE = re.compile(r"^[0-9a-f]{2}([:-]?)[0-9a-f]{2}(\1[0-9a-f]{2}){4}$", re.I)
MAX_QUERY = 255
# BIOS settings at the microversion that returns them in detail.
BIOS_MICROVERSION = "1.74"


class InvalidQuery(ValueError):
    """Not something a node can be found by."""


def sanitise(value):
    """``value`` with every secret-looking key's value replaced by HIDDEN, and Ironic's links dropped."""
    if isinstance(value, dict):
        return {k: (HIDDEN if SECRET_RE.search(str(k)) and v not in (None, "", "******") else sanitise(v))
                for k, v in value.items() if k != "links"}
    if isinstance(value, list):
        return [sanitise(v) for v in value]
    return value


def normalise_mac(text):
    """``aa:bb:cc:dd:ee:ff`` for a MAC address in any common spelling, or None."""
    text = (text or "").strip()
    if not MAC_RE.match(text):
        return None
    digits = re.sub(r"[^0-9a-f]", "", text.lower())
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def classify(query):
    """``(kind, value)``: ``uuid``, ``mac``, ``address`` (IP) or ``name``; InvalidQuery otherwise."""
    query = (query or "").strip()
    if not query:
        raise InvalidQuery("Enter a node name or UUID, an instance UUID, a MAC address or a BMC address.")
    if len(query) > MAX_QUERY or any(ord(c) < 32 or c.isspace() for c in query):
        raise InvalidQuery(f"{query!r} is not a node name, UUID, MAC address or BMC address.")
    if UUID_RE.match(query):
        return "uuid", query.lower()
    mac = normalise_mac(query)
    if mac:
        return "mac", mac
    try:
        return "address", str(ipaddress.ip_address(query.strip("[]")))
    except ValueError:
        return "name", query


def _is_not_found(exc):
    return type(exc).__name__ in ("NotFoundException", "ResourceNotFound") or \
        getattr(exc, "status_code", None) == 404


def _is_forbidden(exc):
    return type(exc).__name__ == "ForbiddenException" or getattr(exc, "status_code", None) == 403


class BaremetalBackend(Backend):
    """Queries Ironic (and Nova, Neutron and Keystone for the instance) over the shared connection."""

    # -- lists and search ------------------------------------------------------

    def nodes(self):
        """Every node, with details."""
        found = []
        with self.timed("bare metal nodes", lambda: f"{len(found)} node(s)"):
            found = [sanitise(to_plain(n)) for n in self.conn.baremetal.nodes(details=True)]
        return found

    def find(self, query):
        """``{"query", "kind", "nodes": [...], "matched_by": {uuid: reason}}`` for a search."""
        from .viewmodel import bmc

        kind, value = classify(query)
        bm = self.conn.baremetal
        result = {"query": query, "kind": kind, "nodes": [], "matched_by": {}}

        def add(node, reason):
            node = sanitise(to_plain(node))
            if node.get("uuid") not in result["matched_by"]:
                result["nodes"].append(node)
                result["matched_by"][node.get("uuid")] = reason

        with self.timed(query, lambda: f"{len(result['nodes'])} node(s)"):
            if kind in ("uuid", "name"):
                node = self._get_node(value)
                if node is not None:
                    add(node, "node UUID" if kind == "uuid" else "node name")
            if kind == "uuid" and not result["nodes"]:
                for node in bm.nodes(details=True, instance_id=value):
                    add(node, "instance UUID")
            if kind == "mac":
                for port in bm.ports(details=True, address=value):
                    port = to_plain(port)
                    node = self._get_node(port.get("node_uuid"))
                    if node is not None:
                        add(node, f"port MAC {value}")
                for group in bm.port_groups(details=True, address=value):
                    group = to_plain(group)
                    node = self._get_node(group.get("node_uuid"))
                    if node is not None:
                        add(node, f"port group MAC {value}")
            if kind in ("address", "name") and not result["nodes"]:
                wanted = value.lower()
                for node in bm.nodes(details=True):
                    plain = sanitise(to_plain(node))
                    controller = bmc(plain)
                    if controller and (controller.get("host") or "").lower().strip("[]") == wanted:
                        add(node, f"BMC address {value}")
        return result

    def _get_node(self, node_id):
        if not node_id:
            return None
        try:
            return self.conn.baremetal.get_node(node_id)
        except Exception as exc:  # noqa: BLE001
            if _is_not_found(exc):
                return None
            raise

    def by_instance(self, server_id):
        """The UUID of the node running instance ``server_id``, or None."""
        with self.timed(f"node of instance {server_id}", lambda: ""):
            nodes = list(self.conn.baremetal.nodes(instance_id=server_id))
        return nodes[0].id if nodes else None

    # -- one node ---------------------------------------------------------------

    def node(self, node_id):
        """Everything about one node (see the module docstring); None if Ironic has no such node."""
        bm = self.conn.baremetal
        warnings, warned, notes = [], set(), []

        def optional(label, fn, default=None):
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001 - the SDK raises many types
                log.info("%s unavailable for node %s: %s", label, node_id, exc)
                if label not in warned:
                    warned.add(label)
                    warnings.append(f"{label} unavailable: {exc}")
                return default

        result = {}
        with self.timed(f"bare metal node {node_id}", lambda: f"{len(result.get('ports', []))} port(s)"):
            found = self._get_node(node_id)
            if found is None:
                return None
            node = sanitise(to_plain(found))
            uuid = node.get("uuid") or node_id
            result["node"] = node
            result["ports"] = optional(
                "Bare metal ports", lambda: [sanitise(to_plain(p)) for p in bm.ports(details=True, node=uuid)], [])
            result["ports"].sort(key=lambda p: (p.get("address") or ""))
            result["port_groups"] = optional(
                "Port groups", lambda: [sanitise(to_plain(g)) for g in bm.port_groups(details=True, node=uuid)], [])
            result["conductor"] = optional(
                "Conductor", lambda: sanitise(to_plain(bm.get_conductor(node["conductor"])))) \
                if node.get("conductor") else None
            result["chassis"] = optional(
                "Chassis", lambda: sanitise(to_plain(bm.get_chassis(node["chassis_uuid"])))) \
                if node.get("chassis_uuid") else None
            result.update(self._inventory(uuid, notes))
            result["firmware"] = self._firmware(uuid, optional)
            result["bios"] = optional("BIOS settings", lambda: self._bios(uuid))
            result["volume_connectors"] = optional(
                "Volume connectors",
                lambda: [sanitise(to_plain(c)) for c in bm.volume_connectors(details=True, node=uuid)], [])
            result["volume_targets"] = optional(
                "Volume targets",
                lambda: [sanitise(to_plain(t)) for t in bm.volume_targets(details=True, node=uuid)], [])
            result["instance"] = self._instance(node.get("instance_uuid"), optional)
            result["networks"] = self._vifs(result["ports"] + result["port_groups"], optional)
        result["warnings"], result["notes"] = warnings, notes
        return result

    def _inventory(self, uuid, notes):
        """The hardware inventory: Ironic's own store (API 1.81+), else ironic-inspector's data."""
        out = {"inventory": None, "plugin_data": None, "inventory_source": None}
        problems = []
        try:
            data = self.conn.baremetal.get_node_inventory(uuid) or {}
            out.update(inventory=sanitise(data.get("inventory")) or None,
                       plugin_data=sanitise(data.get("plugin_data")) or None, inventory_source="ironic")
            if out["inventory"]:
                return out
        except Exception as exc:  # noqa: BLE001
            log.info("Ironic inventory unavailable for %s: %s", uuid, exc)
            problems.append(f"Ironic: {exc}")
        try:
            data = self.conn.baremetal_introspection.get_introspection_data(uuid) or {}
            inventory = data.get("inventory")
            if inventory:
                rest = {k: v for k, v in data.items() if k != "inventory"}
                out.update(inventory=sanitise(inventory), plugin_data=sanitise(rest) or None,
                           inventory_source="inspector")
                return out
        except Exception as exc:  # noqa: BLE001 - no inspector, or never introspected
            log.info("Inspector data unavailable for %s: %s", uuid, exc)
            problems.append(f"ironic-inspector: {exc}")
        notes.append("No hardware inventory: the node hasn't been inspected, or the inspection data isn't "
                     "stored" + (f" ({'; '.join(problems)})" if problems else "") + ". The hardware below "
                     "comes from the node's properties.")
        out["inventory_source"] = None
        return out

    def _firmware(self, uuid, optional):
        def read():
            data = self.conn.baremetal.list_node_firmware(uuid)
            if isinstance(data, dict):
                data = data.get("firmware")
            return [sanitise(f) for f in data or []]
        return optional("Firmware components", read)

    def _bios(self, uuid):
        from openstack import exceptions

        response = self.conn.baremetal.get(f"/nodes/{uuid}/bios?detail=True", microversion=BIOS_MICROVERSION)
        if response.status_code == 406:  # older Ironic: settings without the details
            response = self.conn.baremetal.get(f"/nodes/{uuid}/bios")
        exceptions.raise_from_response(response)
        return sanitise(response.json().get("bios") or [])

    def _instance(self, server_id, optional):
        if not server_id:
            return None

        def read():
            server = to_plain(self.conn.compute.get_server(server_id))
            pid = server.get("tenant_id")
            project = None
            if pid:
                try:
                    project = self.conn.identity.get_project(pid).name
                except Exception as exc:  # noqa: BLE001 - needs a Keystone reader role
                    log.info("Project %s name unavailable: %s", pid, exc)
            return {"id": server_id, "name": server.get("name"), "status": server.get("status"),
                    "project_id": pid, "project_name": project,
                    "flavor": (server.get("flavor") or {}).get("original_name"),
                    "addresses": sorted(a.get("addr") for net in (server.get("addresses") or {}).values()
                                        for a in net if a.get("addr"))}

        return optional("Instance details (Nova)", read) or {"id": server_id}

    def _vifs(self, ports, optional):
        """Attach to each port (or group) the Neutron port of its VIF as ``vif``; returns network names."""
        net = self.conn.network
        names = {}
        for port in ports:
            info = port.get("internal_info") or {}
            vif = info.get("tenant_vif_port_id") or (port.get("extra") or {}).get("vif_port_id")
            port["vif"] = None
            if not vif:
                continue
            neutron = optional("Neutron ports", lambda vif=vif: sanitise(to_plain(net.get_port(vif))))
            port["vif"] = neutron or {"id": vif}
            network_id = (neutron or {}).get("network_id")
            if network_id and network_id not in names:
                names[network_id] = optional("Network names", lambda nid=network_id: net.get_network(nid).name)
        return names
