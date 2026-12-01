"""The ``openstack`` commands that create a VLAN provider network, worked out from the form.

Nothing is created here: :func:`build` only checks the inputs and writes the
commands for an administrator to run.

The network is a ``vlan`` provider network on a physical network
(``--provider-physical-network``) with the VLAN tag as its segment; the VLAN
must already be trunked to the hypervisors (and to the network nodes for
DHCP). It gets one subnet, and each chosen project gets an
``access_as_shared`` RBAC policy (rather than ``--share``, which would give
it to every project).

Defaults come from the ``networks:`` section of the suite's settings file
(:mod:`osviz.settings`), read by :func:`defaults`.
"""

import dataclasses
import ipaddress
import re

from osviz.display import cli

MAX_DNS = 5             # Neutron's default max_dns_nameservers
VLAN_RANGE = (1, 4094)
REQUIRED = ("vlan", "prefix", "physnet")  # required, in form order
LABELS = {"vlan": "VLAN tag", "prefix": "IP prefix", "physnet": "Physical network"}


@dataclasses.dataclass(frozen=True)
class Defaults:
    physical_network: str = "physnet1"
    physical_networks: tuple = ()          # offered as suggestions
    dns_servers: tuple = ()
    dhcp: bool = True
    disable_port_security: bool = False
    network_name: str = "vlan{vlan}"       # {vlan}, {prefix} (dots/colons as given, "/" as "-")
    subnet_name: str = "{network}-subnet"  # also {vlan}, {prefix}


class DefaultsError(ValueError):
    pass


def _strings(value, key):
    if value is None:
        return ()
    if isinstance(value, str):
        value = re.split(r"[\s,]+", value.strip())
    if not isinstance(value, list):
        raise DefaultsError(f"networks.{key}: must be a list")
    return tuple(str(v).strip() for v in value if str(v).strip())


def defaults(section):
    """:class:`Defaults` from the settings file's ``networks:`` section, or raise :class:`DefaultsError`."""
    problems = []
    d = Defaults()
    dns = _strings(section.get("dns_servers"), "dns_servers")
    for server in dns:
        try:
            ipaddress.ip_address(server)
        except ValueError:
            problems.append(f"networks.dns_servers: {server!r} is not an IP address")
    physnets = _strings(section.get("physical_networks"), "physical_networks")
    physnet = str(section.get("physical_network") or (physnets[0] if physnets else d.physical_network)).strip()
    dhcp = section.get("dhcp", d.dhcp)
    if not isinstance(dhcp, bool):
        problems.append("networks.dhcp: must be true or false")
    no_port_security = section.get("disable_port_security", d.disable_port_security)
    if not isinstance(no_port_security, bool):
        problems.append("networks.disable_port_security: must be true or false")
    names = {}
    for key in ("network_name", "subnet_name"):
        template = str(section.get(key) or getattr(d, key))
        try:
            template.format(vlan=100, prefix="192.0.2.0-24", network="n")
        except (KeyError, IndexError, ValueError) as exc:
            problems.append(f"networks.{key}: only {{vlan}}, {{prefix}} and {{network}} may be used ({exc})")
        names[key] = template
    if problems:
        raise DefaultsError("; ".join(problems))
    if physnet not in physnets:
        physnets = (physnet,) + physnets
    return Defaults(physical_network=physnet, physical_networks=physnets, dns_servers=dns, dhcp=dhcp,
                    disable_port_security=no_port_security, **names)


def _last(args, key):
    values = args.getlist(key) if hasattr(args, "getlist") else [args[key]] if key in args else []
    return values[-1] if values else None


def form_from(args, d):
    """The form's values from the query string; a first visit (no ``vlan`` field) gets the defaults."""
    first = "vlan" not in args
    dhcp = _last(args, "dhcp")
    no_port_security = _last(args, "no_port_security")
    projects = args.getlist("project") if hasattr(args, "getlist") else list(args.get("project") or [])
    return {
        "vlan": (_last(args, "vlan") or "").strip(),
        "prefix": (_last(args, "prefix") or "").strip(),
        "physnet": (d.physical_network if first else (_last(args, "physnet") or "")).strip(),
        "name": (_last(args, "name") or "").strip(),
        "subnet_name": (_last(args, "subnet_name") or "").strip(),
        "gateway": (_last(args, "gateway") or "").strip(),
        "pool_start": (_last(args, "pool_start") or "").strip(),
        "pool_end": (_last(args, "pool_end") or "").strip(),
        "dhcp": d.dhcp if dhcp is None else dhcp == "1",
        "no_port_security": (d.disable_port_security if no_port_security is None
                             else no_port_security == "1"),
        "dns": ", ".join(d.dns_servers) if first else (_last(args, "dns") or "").strip(),
        "projects": list(dict.fromkeys(p.strip() for p in projects if p.strip())),
    }


def _prefix_text(net):
    return str(net).replace("/", "-")


def _overlaps(net, cidr):
    try:
        other = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False
    return other.version == net.version and net.overlaps(other)


def _segments(network):
    """``[(type, physical network, segment)]`` of an existing network, single- or multi-segment."""
    segments = network.get("segments")
    if segments:
        return [(s.get("provider:network_type"), s.get("provider:physical_network"),
                 s.get("provider:segmentation_id")) for s in segments]
    return [(network.get("provider:network_type"), network.get("provider:physical_network"),
             network.get("provider:segmentation_id"))]


def _usable(net):
    """First and last address an instance can have: not the network address (nor IPv4's broadcast)."""
    last = net.broadcast_address - 1 if net.version == 4 else net.broadcast_address
    return net.network_address + 1, last


def allocation_pool(net, gateway, start_text, end_text, errors):
    """``(start, end)`` of the allocation pool, or None (with ``errors["pool"]``).

    An empty end comes from the prefix: its usable addresses, less the gateway
    at either end (a gateway in the middle: the larger part on either side).
    """
    lo, hi = _usable(net)
    gw = None if gateway in (None, "none") else ipaddress.ip_address(gateway)
    if gw == lo:
        lo += 1
    elif gw == hi:
        hi -= 1
    elif gw is not None and lo < gw < hi:
        if int(gw) - int(lo) > int(hi) - int(gw):
            hi = gw - 1
        else:
            lo = gw + 1
    bounds = []
    for text, default, which in ((start_text, lo, "start"), (end_text, hi, "end")):
        if not text:
            bounds.append(default)
            continue
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            errors["pool"] = f"The {which} of the allocation range is an IP address in the prefix."
            return None
        if ip not in net:
            errors["pool"] = f"The {which} of the allocation range, {ip}, isn't in {net}."
            return None
        if not _usable(net)[0] <= ip <= _usable(net)[1]:
            errors["pool"] = f"The {which} of the allocation range, {ip}, is the " \
                             f"{'network' if ip == net.network_address else 'broadcast'} address."
            return None
        bounds.append(ip)
    start, end = bounds
    if start > end:
        errors["pool"] = f"The allocation range starts ({start}) after it ends ({end})."
        return None
    if gw is not None and start <= gw <= end:
        errors["pool"] = f"The gateway {gw} is inside the allocation range {start}-{end}; Neutron refuses that."
        return None
    return str(start), str(end)


def build(form, d, existing=None, projects=None):
    """``{missing, errors, warnings, notes, network, subnet, commands: [{text, note}], script}``.

    ``commands`` is empty until every required field is filled and valid.
    ``existing`` (``{networks, subnets}``, API names) gives warnings about
    clashes; ``projects`` (id → name) checks the chosen projects. Either may
    be None when unavailable.
    """
    out = {"missing": [], "errors": {}, "warnings": [], "notes": [], "commands": [], "script": "",
           "network": None, "subnet": None, "version": None}
    errors = out["errors"]
    for key in REQUIRED:
        if not form[key]:
            out["missing"].append(LABELS[key])

    vlan = None
    if form["vlan"]:
        try:
            vlan = int(form["vlan"])
            if not VLAN_RANGE[0] <= vlan <= VLAN_RANGE[1]:
                raise ValueError
        except ValueError:
            errors["vlan"] = f"A VLAN tag is a whole number from {VLAN_RANGE[0]} to {VLAN_RANGE[1]}."
            vlan = None

    net = None
    if form["prefix"]:
        try:
            net = ipaddress.ip_network(form["prefix"], strict=False)
        except ValueError:
            errors["prefix"] = "Give the prefix as an address and length, e.g. 192.0.2.0/24 or 2001:db8:10::/64."
        else:
            if "/" not in form["prefix"]:
                errors["prefix"] = f"Give the prefix length too, e.g. {net.network_address}/24."
                net = None
            elif ipaddress.ip_interface(form["prefix"]).ip != net.network_address:
                errors["prefix"] = f"{form['prefix']} has host bits set: the prefix is {net}."
                net = None
            elif net.version == 4 and net.prefixlen > 29:
                errors["prefix"] = "An IPv4 prefix needs to be /29 or larger (a gateway, DHCP and instances)."
                net = None
            elif net.version == 6 and net.prefixlen > 64 and not form["dhcp"]:
                errors["prefix"] = "SLAAC (IPv6 without DHCP) needs a /64."
                net = None
            elif net.version == 6 and net.prefixlen > 120:
                errors["prefix"] = "An IPv6 prefix needs to be /120 or larger."
                net = None
    out["version"] = net.version if net else None

    if form["physnet"] and re.search(r"\s", form["physnet"]):
        errors["physnet"] = "A physical network name has no spaces."

    gateway = None
    if net:
        text = form["gateway"]
        if not text:
            gateway = str(net.network_address + 1)
        elif text.lower() == "none":
            gateway = "none"
        else:
            try:
                ip = ipaddress.ip_address(text)
            except ValueError:
                errors["gateway"] = "The gateway is an IP address in the prefix, or none."
            else:
                if ip not in net:
                    errors["gateway"] = f"{ip} isn't in {net}."
                elif ip == net.network_address or (net.version == 4 and ip == net.broadcast_address):
                    errors["gateway"] = f"{ip} is the {'network' if ip == net.network_address else 'broadcast'} address."
                else:
                    gateway = str(ip)

    pool = None
    if net and "gateway" not in errors:
        pool = allocation_pool(net, gateway, form["pool_start"], form["pool_end"], errors)

    dns = []
    for server in [s for s in re.split(r"[\s,;]+", form["dns"]) if s]:
        try:
            ip = ipaddress.ip_address(server)
        except ValueError:
            errors["dns"] = f"{server!r} isn't an IP address."
            break
        if net and ip.version != net.version:
            out["notes"].append(f"DNS server {ip} is left out: it isn't IPv{net.version}, like the subnet.")
            continue
        if str(ip) not in dns:
            dns.append(str(ip))
    if len(dns) > MAX_DNS:
        out["warnings"].append(f"Neutron accepts {MAX_DNS} DNS servers per subnet by default "
                               f"(max_dns_nameservers); {len(dns)} are given.")

    unknown = [p for p in form["projects"] if projects is not None and p not in projects]
    if unknown:
        errors["projects"] = "Unknown project: " + ", ".join(unknown)

    prefix_text = _prefix_text(net) if net else ""
    name = form["name"]
    if not name and vlan is not None:
        name = d.network_name.format(vlan=vlan, prefix=prefix_text, network="")
    subnet_name = form["subnet_name"]
    if not subnet_name and name and (net or "{prefix}" not in d.subnet_name):
        subnet_name = d.subnet_name.format(vlan=vlan if vlan is not None else "", prefix=prefix_text, network=name)
    out["network"], out["subnet"] = name or None, subnet_name or None

    if existing:
        for n in existing.get("networks") or []:
            if name and n.get("name") == name:
                out["warnings"].append(f"A network called {name} already exists ({n.get('id')}): choose another "
                                       f"name, or the subnet and RBAC commands can't tell them apart.")
            if vlan is not None and form["physnet"]:
                for kind, physnet, segment in _segments(n):
                    if kind == "vlan" and physnet == form["physnet"] and str(segment) == str(vlan):
                        out["warnings"].append(f"VLAN {vlan} on {physnet} is already network "
                                               f"{n.get('name') or n.get('id')} ({n.get('id')}); Neutron will refuse "
                                               f"a second network on it.")
        if net:
            names = {n.get("id"): n.get("name") or n.get("id") for n in existing.get("networks") or []}
            for s in existing.get("subnets") or []:
                if _overlaps(net, s.get("cidr")):
                    out["warnings"].append(f"{net} overlaps subnet {s.get('name') or s.get('id')} ({s.get('cidr')}) "
                                           f"of network {names.get(s.get('network_id'), s.get('network_id'))}.")

    if out["missing"] or errors:
        return out

    commands = out["commands"]
    args = ["network", "create", "--provider-network-type", "vlan", "--provider-physical-network", form["physnet"],
            "--provider-segment", vlan, "--description", f"VLAN {vlan} provider network ({net})"]
    if form["no_port_security"]:
        args.append("--disable-port-security")
    commands.append({"text": cli(*args, name),
                     "note": f"The network: VLAN {vlan} on {form['physnet']}, not shared with every project"
                             + (", with port security disabled." if form["no_port_security"] else ".")})
    args = ["subnet", "create", "--network", name, "--subnet-range", str(net)]
    if net.version == 6:
        args += ["--ip-version", "6", "--ipv6-address-mode", "dhcpv6-stateful" if form["dhcp"] else "slaac"]
    args += ["--gateway", gateway, "--allocation-pool", f"start={pool[0]},end={pool[1]}",
             "--dhcp" if form["dhcp"] else "--no-dhcp"]
    for server in dns:
        args += ["--dns-nameserver", server]
    args.append(subnet_name)
    commands.append({"text": cli(*args),
                     "note": (f"The subnet {net}, gateway {gateway}, addresses {pool[0]} to {pool[1]}"
                              + (", with DHCP" if form["dhcp"] else ", without DHCP")
                              + (f", DNS {', '.join(dns)}" if dns else ", no DNS servers") + ".")})
    for project in form["projects"]:
        label = (projects or {}).get(project) or project
        commands.append({"text": cli("network", "rbac", "create", "--type", "network", "--action", "access_as_shared",
                                     "--target-project", project, name),
                         "note": f"Shares it with project {label}.", "project": label})
    if not form["projects"]:
        out["notes"].append("No projects chosen: only the admin project can use the network until it gets an "
                            "access_as_shared RBAC policy.")
    if form["no_port_security"]:
        out["notes"].append("Port security disabled: new ports on the network get no security groups and no "
                            "anti-spoofing (allowed address) checks, so instances can send from any address. Ports "
                            "can still turn it on one by one.")
    if net.version == 6 and not form["dhcp"]:
        out["notes"].append("Without DHCP, instances get IPv6 addresses by SLAAC: the router on the VLAN must "
                            "send router advertisements for the prefix.")
    if net.version == 6 and form["dhcp"]:
        out["notes"].append("DHCPv6 stateful: the router on the VLAN must send router advertisements with the "
                            "managed (M) flag, since Neutron doesn't route this network.")

    lines = []
    for c in commands:
        if c.get("project"):
            lines.append("# Share with project " + re.sub(r"[\x00-\x1f\x7f]", " ", c["project"]))
        lines.append(c["text"])
    out["script"] = "\n".join(lines)
    return out
