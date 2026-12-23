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

"""Map an IP address or host name to Nova instances through the OpenStack SDK.

``find(query)`` returns::

    {
        "query": "...",
        "kind": "ip" | "dns",
        "addresses": ["10.0.0.5", ...],        # what the query resolved to
        "instances": [{
            "id", "name", "status",
            "user_id", "user_name",            # owner; name None if Keystone won't say
            "project_id", "project_name",
            "addresses": ["10.0.0.5", ...],
            "matched_by": ["fixed IP 10.0.0.5", "floating IP ...", "name"],
            "deleted": False, "deleted_at": None,   # True and the time for a deleted instance
            "baremetal_node": "<uuid>" | None,      # the Ironic node it runs (or ran) on
        }],
        "notes": ["...", ...],                 # addresses on ports that aren't instances
        "dns_error": "..." | None,             # the host name didn't resolve
    }

An address matches an instance through a Neutron port: a fixed IP on the
port, or a floating IP associated with it. A host name is resolved through
DNS, and also matched against instance names (the whole name, and its first
label), so instances whose names aren't in DNS are still found.

In ``regex`` mode the query is a Python regular expression, searched for
anywhere in each instance name and ignoring case (anchor it with ``^``/``$``).
It is applied here to one ID-and-name listing of the servers rather than
sent to Nova, whose name filter is a database regex whose dialect and case
sensitivity depend on the database. At most :data:`MAX_REGEX_MATCHES`
instances are looked up; a note says when there were more. ``kind`` is then
``"regex"``.

With ``deleted=True`` (**Include deleted**), deleted instances are searched
too. Nova keeps their database rows (until an operator archives or purges
them), which an admin can list with ``deleted=true``; Neutron keeps nothing,
so an address is matched against the addresses Nova recorded for the
instance (Nova's ``ip``/``ip6`` filter, a regex over its network info cache)
rather than through ports. Names and regexes match as for live instances.
Deleted rows come from the listing (``get_server`` no longer finds them) and
carry ``deleted`` and ``deleted_at``. When the credential may not list deleted
instances, a note says so and the live results still show.
"""

import ipaddress
import logging
import re
import socket

from instance_viz.backend import SERVER_HIDDEN, name_pattern
from osviz.client import Backend, to_plain
from osviz.ironic import node_of

log = logging.getLogger(__name__)

# Neutron device_owner prefixes of ports that belong to Nova servers.
SERVER_OWNERS = ("compute:", "baremetal:")
MAX_QUERY = 253
MAX_PATTERN = 200
MAX_REGEX_MATCHES = 100
# Search modes: query parameter value -> label.
MODES = {"address": "Address or host name", "regex": "Name (regex)"}
# RFC 1123 host name: dot-separated labels of letters, digits and hyphens.
_LABEL = r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
# Instance names may also contain underscores, which DNS doesn't allow.
_HOSTNAME_RE = re.compile(r"^(?!-)[A-Za-z0-9_-]{1,63}(?<!-)" + rf"(\.{_LABEL})*\.?$")


class InvalidQuery(ValueError):
    """The input is neither an IP address nor a host name."""


def parse(query):
    """``(kind, value)`` for the input: ``("ip", "10.0.0.5")`` or ``("dns", "web-01.example.com")``."""
    query = (query or "").strip()
    if not query:
        raise InvalidQuery("Enter an IP address or host name.")
    if len(query) > MAX_QUERY:
        raise InvalidQuery("That is too long to be an IP address or host name.")
    try:
        return "ip", str(ipaddress.ip_address(query.split("%", 1)[0]))
    except ValueError:
        pass
    if not _HOSTNAME_RE.match(query):
        raise InvalidQuery(f"{query!r} is not a valid IP address or host name.")
    return "dns", query.rstrip(".")


def compile_pattern(pattern):
    """The name regular expression, compiled to ignore case; :class:`InvalidQuery` if it isn't one."""
    pattern = (pattern or "").strip()
    if not pattern:
        raise InvalidQuery("Enter a regular expression for the instance name.")
    if len(pattern) > MAX_PATTERN or any(ord(c) < 32 for c in pattern):
        raise InvalidQuery(f"The regular expression must be at most {MAX_PATTERN} printable characters.")
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise InvalidQuery(f"{pattern!r} is not a valid regular expression: {exc}.") from exc


def regex_matches(rx, servers, notes):
    """``[(id, name)]`` of the servers whose name matches, sorted by name, capped at MAX_REGEX_MATCHES."""
    found = sorted(((sid, name) for sid, name in servers if rx.search(name or "")),
                   key=lambda s: ((s[1] or "").lower(), s[0]))
    if len(found) > MAX_REGEX_MATCHES:
        notes.append(f"{len(found)} instances match; showing the first {MAX_REGEX_MATCHES} by name. "
                     "Narrow the expression to see the rest.")
    return found[:MAX_REGEX_MATCHES]


def name_candidates(hostname):
    """Instance names a host name may stand for: the whole name and its first label."""
    names = [hostname]
    short = hostname.split(".", 1)[0]
    if short != hostname:
        names.append(short)
    return names


def resolve_dns(hostname):
    """The host name's addresses (empty if it doesn't resolve) and an error message or None."""
    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        return [], f"DNS: {hostname!r} did not resolve ({getattr(exc, 'strerror', None) or exc})."
    addresses = []
    for *_rest, sockaddr in infos:
        addr = str(ipaddress.ip_address(sockaddr[0].split("%", 1)[0]))
        if addr not in addresses:
            addresses.append(addr)
    return addresses, None


def _is_forbidden(exc):
    return type(exc).__name__ == "ForbiddenException" or getattr(exc, "status_code", None) == 403


def _is_not_found(exc):
    return type(exc).__name__ in ("NotFoundException", "ResourceNotFound")


def sort_instances(instances):
    """Instances sorted by name, then project, live before deleted, newest deleted first, then ID."""
    def key(i):
        deleted_at = i.get("deleted_at") or ""
        return ((i.get("name") or "").lower(),
                (i.get("project_name") or i.get("project_id") or "").lower(),
                bool(i.get("deleted")),
                "".join(chr(0x10FFFF - ord(c)) for c in deleted_at),  # descending
                i.get("id") or "")
    return sorted(instances, key=key)


def address_filter(address):
    """Nova's server-list filter for exactly this address: ``{"ipv4_address" | "ipv6_address": regex}``."""
    parsed = ipaddress.ip_address(address)
    return {"ipv6_address" if parsed.version == 6 else "ipv4_address": "^" + re.escape(address) + "$"}


DELETED_FORBIDDEN = ("Deleted instances weren't searched: this credential may not list them "
                     "(it needs the admin role).")


class AddressBackend(Backend):
    """Queries Neutron, Nova and Keystone over the shared connection."""

    def resolve(self, hostname):
        return resolve_dns(hostname)

    def find(self, query, mode="address", deleted=False):
        if mode not in MODES:
            raise InvalidQuery(f"Unknown search mode {mode!r}.")
        if mode == "regex":
            rx = compile_pattern(query)
            kind, value = "regex", query.strip()
        else:
            kind, value = parse(query)
        result = {"query": query, "kind": kind, "addresses": [], "instances": [], "notes": [], "dns_error": None}
        matches = {}  # server id -> ["fixed IP 10.0.0.5", ...]
        gone = {}  # deleted server id -> (server from the deleted listing, reasons)

        def match(server_id, reason):
            reasons = matches.setdefault(server_id, [])
            if reason not in reasons:
                reasons.append(reason)

        with self.timed(query, lambda: f"{len(result['instances'])} instance(s)"):
            if kind == "regex":
                for server_id, _name in regex_matches(rx, self._all_names(), result["notes"]):
                    match(server_id, "name regex")
            elif kind == "ip":
                result["addresses"] = [value]
            else:
                result["addresses"], result["dns_error"] = self.resolve(value)
            for address in result["addresses"]:
                self._by_address(address, match, result["notes"])
            if kind == "dns":
                for server in self._by_name(value):
                    match(server["id"], "name")
            if deleted:
                self._deleted(kind, value, result, gone, rx if kind == "regex" else None)

            users, projects = {}, {}
            for server_id, reasons in matches.items():
                server = None if server_id in gone else self._server(server_id)
                if server is None:
                    if server_id in gone:  # e.g. a port left behind by a deleted instance
                        gone[server_id][1][:0] = [r for r in reasons if r not in gone[server_id][1]]
                    else:
                        result["notes"].append(f"Instance {server_id} (from {', '.join(reasons)}) no longer exists.")
                    continue
                result["instances"].append(self._row(server, reasons, users, projects))
            for server, reasons in gone.values():
                result["instances"].append(self._row(server, reasons, users, projects))
        result["instances"] = sort_instances(result["instances"])
        return result

    def _by_address(self, address, match, notes):
        """Match instances whose ports have ``address`` as a fixed or floating IP."""
        net = self.conn.network
        for port in net.ports(fixed_ips=[f"ip_address={address}"]):
            self._port_match(to_plain(port), f"fixed IP {address}", match, notes, address)
        for fip in net.ips(floating_ip_address=address):
            fip = to_plain(fip)
            if not fip.get("port_id"):
                notes.append(f"{address} is a floating IP ({fip.get('id')}) that isn't associated with a port.")
                continue
            try:
                port = to_plain(net.get_port(fip["port_id"]))
            except Exception as exc:  # noqa: BLE001
                if not _is_not_found(exc):
                    raise
                notes.append(f"{address} is a floating IP on port {fip['port_id']}, which no longer exists.")
                continue
            self._port_match(port, f"floating IP {address}", match, notes, address)

    @staticmethod
    def _port_match(port, reason, match, notes, address):
        owner, device = port.get("device_owner") or "", port.get("device_id")
        if device and owner.startswith(SERVER_OWNERS):
            match(device, reason)
        else:
            notes.append(f"{address} is on port {port.get('id')}, which is not an instance's "
                         f"(device owner: {owner or 'none'}"
                         + (f", device {device}" if device else "") + ").")

    def _by_name(self, hostname):
        """Servers whose name is the host name or its first label, ignoring case."""
        compute, found = self.conn.compute, {}
        for name in name_candidates(hostname):
            pattern = name_pattern(name)
            try:
                servers = list(compute.servers(all_projects=True, name=pattern))
            except Exception as exc:  # noqa: BLE001
                if not _is_forbidden(exc):
                    raise
                log.info("Listing servers in all projects is not allowed; searching own project")
                servers = list(compute.servers(name=pattern))
            for s in servers:
                if (s.name or "").lower() == name.lower():
                    found[s.id] = {"id": s.id, "name": s.name}
        return list(found.values())

    def _all_names(self):
        """``[(id, name)]`` of every server the credential can list (its own project if not all)."""
        compute = self.conn.compute
        try:
            servers = list(compute.servers(details=False, all_projects=True))
        except Exception as exc:  # noqa: BLE001
            if not _is_forbidden(exc):
                raise
            log.info("Listing servers in all projects is not allowed; searching own project")
            servers = list(compute.servers(details=False))
        return [(s.id, s.name) for s in servers]

    def _deleted(self, kind, value, result, gone, rx=None):
        """Add deleted instances matching the search to ``gone``; a note instead if they can't be listed."""
        compute = self.conn.compute

        def listing(**filters):
            return [to_plain(s) for s in compute.servers(deleted_only=True, all_projects=True, **filters)]

        def add(server, reason):
            entry = gone.setdefault(server["id"], ({k: v for k, v in server.items() if k not in SERVER_HIDDEN}, []))
            if reason not in entry[1]:
                entry[1].append(reason)

        try:
            if kind == "regex":
                names = [(s.id, s.name) for s in compute.servers(details=False, deleted_only=True, all_projects=True)]
                notes = []
                for server_id, _name in regex_matches(rx, names, notes):
                    for server in listing(id=server_id):
                        add(server, "name regex")
                result["notes"].extend(n.replace("instances match", "deleted instances match") for n in notes)
                return
            for address in result["addresses"]:
                for server in listing(**address_filter(address)):
                    add(server, f"recorded address {address}")
            if kind == "dns":
                for name in name_candidates(value):
                    for server in listing(name=name_pattern(name)):
                        if (server.get("name") or "").lower() == name.lower():
                            add(server, "name")
        except Exception as exc:  # noqa: BLE001
            if not _is_forbidden(exc):
                raise
            log.info("Listing deleted servers is not allowed: %s", exc)
            gone.clear()
            result["notes"].append(DELETED_FORBIDDEN)

    def _server(self, server_id):
        try:
            server = to_plain(self.conn.compute.get_server(server_id))
        except Exception as exc:  # noqa: BLE001
            if _is_not_found(exc):
                return None
            raise
        return {k: v for k, v in server.items() if k not in SERVER_HIDDEN}

    def _row(self, server, reasons, users, projects):
        uid, pid = server.get("user_id"), server.get("tenant_id")
        return {
            "id": server.get("id"),
            "name": server.get("name"),
            "status": server.get("status"),
            "user_id": uid,
            "user_name": self._name("user", uid, users),
            "project_id": pid,
            "project_name": self._name("project", pid, projects),
            "addresses": sorted({a.get("addr") for net in (server.get("addresses") or {}).values()
                                 for a in net if a.get("addr")}),
            "matched_by": reasons,
            "deleted": bool(server.get("deleted")) or (server.get("status") or "").upper() == "DELETED",
            "deleted_at": server.get("OS-SRV-USG:terminated_at") or None,
            "baremetal_node": node_of(server),
        }

    def _name(self, kind, resource_id, cache):
        """A Keystone user or project name, or None if Keystone won't tell us."""
        if not resource_id:
            return None
        if resource_id not in cache:
            identity = self.conn.identity
            get = identity.get_user if kind == "user" else identity.get_project
            try:
                cache[resource_id] = get(resource_id).name
            except Exception as exc:  # noqa: BLE001 - reading users/projects needs a reader/admin role
                log.info("%s %s name unavailable: %s", kind.capitalize(), resource_id, exc)
                cache[resource_id] = None
        return cache[resource_id]
