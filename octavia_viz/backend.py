"""Collect Octavia load balancer topology through the OpenStack SDK.

Every resource is converted to a plain, JSON-serialisable dict so the rest of
the application never touches SDK objects. The shape of a topology is::

    {
        "match": {"address": "203.0.113.7", "via": "floating IP"},
        "loadbalancer": {...},
        "stats": {...} | None,
        "floating_ips": [{...}, ...],
        "amphorae": [{...}, ...],
        "listeners": [{..., "stats": {...}, "l7policies": [{..., "rules": [...]}]}],
        "pools": [{..., "healthmonitor": {...} | None, "members": [{...}]}],
        "warnings": ["...", ...],
    }
"""

import json
import logging
import os
import threading

from . import apilog

log = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """openstacksdk has no usable cloud configuration."""


def config_problem(cloud=None):
    """Explain why openstacksdk cannot find credentials, or return None.

    When no ``clouds.yaml`` entry is selected, openstacksdk silently falls back
    to ``OS_*`` environment variables and fails later with the unhelpful
    "Auth plugin requires parameters which were not given: auth_url". The
    same happens when the selected file is unreadable, because unreadable
    files are skipped without warning.
    """
    import grp
    import pwd

    from openstack.config import loader as os_loader

    if os.environ.get("OS_AUTH_URL"):
        return None  # credentials come straight from OS_* variables

    config = os_loader.OpenStackConfig()
    wanted = cloud or os.environ.get("OS_CLOUD")
    # Without a file the loader still reports a placeholder "defaults" cloud.
    names = ([n for n in config.get_cloud_names() if n != config.envvar_key]
             if config.config_filename else [])
    if wanted in names or (not wanted and len(names) == 1):
        return None

    user = pwd.getpwuid(os.geteuid()).pw_name
    groups = []
    for gid in dict.fromkeys([os.getegid(), *os.getgroups()]):
        try:
            groups.append(grp.getgrgid(gid).gr_name)
        except KeyError:
            groups.append(str(gid))
    searched = list(dict.fromkeys(getattr(config, "_config_files", os_loader.CONFIG_FILES)))
    problems = []
    file_env = os.environ.get("OS_CLIENT_CONFIG_FILE")
    if file_env and not os.path.exists(file_env):
        problems.append(f"OS_CLIENT_CONFIG_FILE={file_env} does not exist")
    unreadable = [p for p in searched if os.path.exists(p) and not os.access(p, os.R_OK)]
    if unreadable:
        problems.append(f"{', '.join(unreadable)} is not readable by user {user!r} "
                        f"(groups: {', '.join(groups)})")
    if wanted:
        problems.append(f"cloud {wanted!r} not found")
    else:
        problems.append("no cloud selected: set OS_CLOUD (or OCTAVIA_VIZ_CLOUD)")
    if config.config_filename:
        problems.append(f"{config.config_filename} defines: {', '.join(names) or 'no clouds'}")
    else:
        dirs = dict.fromkeys(os.path.dirname(p) or "." for p in searched)
        problems.append(f"no readable clouds.yaml in {', '.join(dirs)}")
    return "OpenStack configuration problem: " + "; ".join(problems)


# Server fields that may hold secrets (user_data, adminPass) or only matter
# when creating a server. They are never passed to the UI or the JSON API.
SERVER_HIDDEN = frozenset({
    "OS-EXT-SRV-ATTR:user_data", "adminPass", "personality", "flavorRef", "imageRef",
    "min_count", "max_count", "networks", "block_device_mapping_v2", "links",
})
# Neutron device_owner prefixes whose device_id is a Nova server.
_SERVER_OWNERS = ("compute:", "baremetal:")


def to_plain(resource):
    """Convert an SDK resource (or anything) into JSON-safe builtins."""
    if resource is None:
        return None
    if hasattr(resource, "to_dict"):
        resource = resource.to_dict(computed=False, original_names=True)
    return json.loads(json.dumps(resource, default=str))


class OpenStackBackend:
    """Queries Octavia and Neutron with a lazily created SDK connection."""

    def __init__(self, cloud=None, region=None, debug=None):
        self._cloud = cloud
        self._region = region
        self._debug = debug
        apilog.configure(debug)
        problem = config_problem(cloud)
        if problem:
            log.error("%s. Lookups will fail until this is fixed.", problem)
        self._conn = None
        self._lock = threading.Lock()

    @property
    def conn(self):
        with self._lock:
            if self._conn is None:
                import openstack

                problem = config_problem(self._cloud)
                if problem:
                    raise ConfigError(problem)
                kwargs = {}
                if self._cloud:
                    kwargs["cloud"] = self._cloud
                if self._region:
                    kwargs["region_name"] = self._region
                self._conn = openstack.connect(**kwargs)
                if self._debug:
                    apilog.instrument(self._conn)
                    apilog.log_connection(self._conn)
            return self._conn

    def reset(self):
        """Drop the connection so the next request re-authenticates."""
        with self._lock:
            self._conn = None

    # -- lookup -----------------------------------------------------------

    def find(self, address):
        """Return ``[(lb, via), ...]`` for load balancers owning ``address``.

        ``address`` may be the VIP itself or a floating IP associated with
        the VIP port.
        """
        lb_api = self.conn.load_balancer
        found = {}
        for lb in lb_api.load_balancers(vip_address=address):
            found[lb.id] = (lb, "VIP address")

        if not found:
            for fip in self.conn.network.ips(floating_ip_address=address):
                if not fip.port_id:
                    continue
                for lb in lb_api.load_balancers(vip_port_id=fip.port_id):
                    found[lb.id] = (lb, "floating IP")
        return list(found.values())

    def lookup(self, addresses):
        """Return a topology dict for every load balancer matching any address."""
        topologies, seen = [], set()
        if self._debug:
            apilog.start_lookup()
        try:
            for address in addresses:
                for lb, via in self.find(address):
                    if lb.id in seen:
                        continue
                    seen.add(lb.id)
                    topologies.append(self.topology(lb.id, {"address": address, "via": via}))
        finally:
            if self._debug:
                apilog.end_lookup(addresses, len(topologies))
        return topologies

    # -- topology ---------------------------------------------------------

    def topology(self, lb_id, match):
        lb_api = self.conn.load_balancer
        warnings = []
        warned = set()

        def warn_once(label, exc):
            # Member lookups repeat per member; report each kind of failure once.
            log.info("%s failed for %s: %s", label, lb_id, exc)
            if label not in warned:
                warned.add(label)
                warnings.append(f"{label} failed: {exc}")

        def optional(label, fn, default=None):
            # Extras (stats, amphorae, FIPs) may need admin rights; never fail on them.
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001 - SDK raises many types
                log.info("%s unavailable for %s: %s", label, lb_id, exc)
                warnings.append(f"{label} unavailable: {exc}")
                return default

        lb = lb_api.get_load_balancer(lb_id)
        lb_dict = to_plain(lb)

        listeners = []
        for ref in lb.listeners or []:
            listener = to_plain(lb_api.get_listener(ref["id"]))
            listener["stats"] = optional(
                f"Statistics for listener {listener['id']}",
                lambda lid=listener["id"]: to_plain(lb_api.get_listener_statistics(lid)),
            )
            policies = []
            for pref in listener.get("l7policies") or []:
                policy = to_plain(lb_api.get_l7_policy(pref["id"]))
                policy["rules"] = [to_plain(r) for r in lb_api.l7_rules(policy["id"])]
                policies.append(policy)
            policies.sort(key=lambda p: p.get("position") or 0)
            listener["l7policies"] = policies  # replaces the bare id references
            listeners.append(listener)

        pools = []
        for ref in lb.pools or []:
            pool = to_plain(lb_api.get_pool(ref["id"]))
            hm_id = pool.get("healthmonitor_id")
            pool["healthmonitor"] = to_plain(lb_api.get_health_monitor(hm_id)) if hm_id else None
            pool["members"] = [to_plain(m) for m in lb_api.members(pool["id"])]
            pools.append(pool)

        servers = {}  # server id -> dict, shared across pools
        for pool in pools:
            for member in pool["members"]:
                member["backend"] = self.member_backend(member, lb_dict, servers, warn_once)

        stats = optional(
            "Load balancer statistics",
            lambda: to_plain(lb_api.get_load_balancer_statistics(lb_id)),
        )
        floating_ips = optional(
            "Floating IPs",
            lambda: [to_plain(f) for f in self.conn.network.ips(port_id=lb.vip_port_id)]
            if lb.vip_port_id
            else [],
            default=[],
        )
        amphorae = optional(
            "Amphorae (admin only)",
            lambda: [to_plain(a) for a in lb_api.amphorae(loadbalancer_id=lb_id)],
            default=[],
        )

        return {
            "match": match,
            "loadbalancer": lb_dict,
            "stats": stats,
            "floating_ips": floating_ips,
            "amphorae": amphorae,
            "listeners": listeners,
            "pools": pools,
            "warnings": warnings,
        }

    # -- member instances -------------------------------------------------

    def member_backend(self, member, lb, servers, warn_once):
        """Find the Neutron port and Nova instance behind a pool member.

        Returns ``{"ports": [...], "instances": [...], "note": str | None,
        "error": str | None}``. The member's ``subnet_id`` narrows the port
        search. Without it, ports on the VIP network are preferred, and every
        candidate is returned if the address is still ambiguous.
        """
        result = {"ports": [], "instances": [], "note": None, "error": None}
        address, subnet = member.get("address"), member.get("subnet_id")
        filters = [f"ip_address={address}"] + ([f"subnet_id={subnet}"] if subnet else [])
        try:
            ports = [to_plain(p) for p in self.conn.network.ports(fixed_ips=filters)]
        except Exception as exc:  # noqa: BLE001
            warn_once("Neutron port lookup for members", exc)
            result["error"] = f"Port lookup failed: {exc}"
            return result

        if len(ports) > 1 and not subnet:
            on_vip_net = [p for p in ports if p.get("network_id") == lb.get("vip_network_id")]
            ports = on_vip_net or ports
        result["ports"] = ports
        if not ports:
            result["note"] = (f"No Neutron port has {address}"
                              + (" on the member's subnet" if subnet else "")
                              + ". The member may be outside OpenStack or in a project you can't see.")
            return result
        if len(ports) > 1:
            result["note"] = (f"{len(ports)} ports have {address} on different networks and the member "
                              "has no subnet_id, so all candidates are shown.")

        for port in ports:
            owner, device = port.get("device_owner") or "", port.get("device_id")
            if not (device and owner.startswith(_SERVER_OWNERS)):
                result["note"] = result["note"] or (
                    f"Port {port['id']} is not attached to an instance "
                    f"(device_owner: {owner or 'none'}).")
                continue
            if device not in servers:
                try:
                    server = to_plain(self.conn.compute.get_server(device))
                    servers[device] = {k: v for k, v in server.items() if k not in SERVER_HIDDEN}
                except Exception as exc:  # noqa: BLE001
                    warn_once("Nova instance lookup for members", exc)
                    result["error"] = f"Instance {device} lookup failed: {exc}"
                    continue
            if servers[device] not in result["instances"]:
                result["instances"].append(servers[device])
        return result
