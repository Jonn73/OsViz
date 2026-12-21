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

"""Turn Ironic nodes into the node list and the node card.

:func:`bmc` derives the node's management controller (BMC) from the driver
fields Ironic keeps in ``driver_info`` (``ipmi_address``, ``redfish_address``,
``drac_address``, ...), cross-checked with the BMC address the inspection
reported, and gives the web interface's URL and the ``ipmitool``/Redfish
commands to reach it. :func:`hardware` identifies the machine (manufacturer,
model, serial number, firmware, CPUs, memory, disks, NICs) from the inspection
inventory, falling back to the node's properties.
"""

import ipaddress
import shlex
from urllib.parse import urlsplit

from osviz.display import cli, fmt, human_bytes, identifier, rows as raw_rows

# driver_info address field, protocol label, prefix of its username/port fields. First match wins.
BMC_FIELDS = (
    ("ipmi_address", "IPMI", "ipmi"),
    ("redfish_address", "Redfish", "redfish"),
    ("drac_address", "iDRAC", "drac"),
    ("ilo_address", "iLO", "ilo"),
    ("irmc_address", "iRMC", "irmc"),
    ("xclarity_address", "XClarity", "xclarity"),
    ("ibmc_address", "iBMC", "ibmc"),
    ("snmp_address", "SNMP (power distribution unit)", "snmp"),
)
DEFAULT_IPMI_PORT = 623
PASSWORD = "<password>"  # placeholder in the commands; the real one never leaves Ironic

POWER = {"power on": "ok", "power off": "off", "error": "bad"}
PROVISION = {
    "active": "ok", "available": "ok", "manageable": "info", "enroll": "info", "verifying": "pending",
    "deploying": "pending", "wait call-back": "pending", "cleaning": "pending", "clean wait": "pending",
    "inspecting": "pending", "inspect wait": "pending", "rescuing": "pending", "rescue wait": "pending",
    "rescue": "warn", "unrescuing": "pending", "deleting": "pending", "adopting": "pending",
    "servicing": "pending", "service wait": "pending", "unprovisioning": "pending",
    "deploy failed": "bad", "clean failed": "bad", "inspect failed": "bad", "rescue failed": "bad",
    "unrescue failed": "bad", "adopt failed": "bad", "service failed": "bad", "error": "bad",
}
INTERFACES = ("bios", "boot", "console", "deploy", "firmware", "inspect", "management", "network", "power",
              "raid", "rescue", "storage", "vendor")
# Row keys whose value gets a copy button.
COPY_KEYS = frozenset({"UUID", "name", "instance", "serial number", "address", "host", "MAC", "conductor",
                       "chassis", "allocation", "owner", "lessee", "BMC MAC", "username", "system ID",
                       "parent node", "hostname"})


def _rows(pairs):
    """Key/value rows from ``(key, value)`` or ``(key, value, copy)``, leaving out empty values."""
    out = []
    for key, value, *copy in pairs:
        if value in (None, "", [], {}):
            continue
        text, pre = fmt(value, key)
        copy_text = identifier(copy[0]) if copy else identifier(value) if key in COPY_KEYS else None
        out.append({"key": key, "value": text, "pre": pre or "\n" in text, "copy_text": copy_text})
    return out


def _host_for_url(host):
    try:
        return f"[{host}]" if ipaddress.ip_address(host).version == 6 else host
    except ValueError:
        return host


def _split_address(raw):
    """``(scheme, host, port)`` of a driver_info address: a URL, ``host``, ``host:port`` or ``[v6]:port``."""
    raw = str(raw).strip()
    if "://" in raw:
        parts = urlsplit(raw)
        try:
            port = parts.port
        except ValueError:
            port = None
        return parts.scheme.lower(), parts.hostname, port
    try:
        return None, str(ipaddress.ip_address(raw.strip("[]"))), None
    except ValueError:
        pass
    if raw.startswith("[") and "]" in raw:  # [v6]:port
        host, _, rest = raw[1:].partition("]")
        port = rest.lstrip(":")
        return None, host, int(port) if port.isdigit() else None
    host, sep, port = raw.rpartition(":")
    if sep and port.isdigit() and host:
        return None, host, int(port)
    return None, raw, None


def _usable(address):
    return bool(address) and address not in ("0.0.0.0", "::", "::0")


def bmc(node, inventory=None):
    """The node's management controller, or None if neither Ironic nor the inspection knows one.

    ``{protocol, field, raw, host, port, username, web_url, system_id, inventory_address,
    inventory_v6_address, mac, interfaces: {management, power, console}, mismatch, commands}``.
    """
    info = node.get("driver_info") or {}
    inventory = inventory or {}
    field, label, prefix, raw = None, None, None, None
    for key, name, pre in BMC_FIELDS:
        if info.get(key):
            field, label, prefix, raw = key, name, pre, info[key]
            break
    inv4 = inventory.get("bmc_address") if _usable(inventory.get("bmc_address")) else None
    inv6 = inventory.get("bmc_v6address") if _usable((inventory.get("bmc_v6address") or "").split("/")[0]) else None
    if not raw and not (inv4 or inv6):
        return None
    if raw:
        scheme, host, port = _split_address(raw)
    else:
        scheme, host, port, label = None, inv4 or inv6.split("/")[0], None, "Reported by inspection"
    port = port or _int(info.get(f"{prefix}_port")) if prefix else port
    username = info.get(f"{prefix}_username") if prefix else None
    if field == "drac_address" and not scheme:
        scheme = info.get("drac_protocol")
    web_scheme = scheme if scheme in ("http", "https") else "https"
    web_port = port if scheme in ("http", "https") and port and port not in (80, 443) else None
    web_url = f"{web_scheme}://{_host_for_url(host)}{f':{web_port}' if web_port else ''}/" if host else None
    system_id = info.get("redfish_system_id")
    mismatch = None
    if raw and inv4 and host and inv4 != host and (inv6 or "").split("/")[0] != host:
        mismatch = (f"The inspection reported the BMC at {inv4}, but Ironic manages it at {host} "
                    f"(driver_info {field}).")
    return {
        "protocol": label, "field": field, "raw": raw, "host": host, "port": port, "username": username,
        "web_url": web_url, "system_id": system_id,
        "inventory_address": inv4, "inventory_v6_address": inv6, "mac": inventory.get("bmc_mac"),
        "interfaces": {k: node.get(f"{k}_interface") for k in ("management", "power", "console")},
        "driver": node.get("driver"), "mismatch": mismatch,
        "commands": _bmc_commands(label if raw else None, host, port, username, scheme, system_id),
    }


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bmc_commands(protocol, host, port, username, scheme, system_id):
    """Shell commands that talk to the BMC directly; the password is a placeholder."""
    if not host:
        return []
    user = username or "<username>"
    if protocol == "IPMI":
        base = ["ipmitool", "-I", "lanplus", "-H", host]
        if port and port != DEFAULT_IPMI_PORT:
            base += ["-p", str(port)]
        base += ["-U", user, "-P", PASSWORD]
        return [shlex.join(base + ["chassis", "power", "status"]),
                shlex.join(base + ["fru", "print"]),
                shlex.join(base + ["mc", "info"]),
                shlex.join(base + ["lan", "print"]),
                shlex.join(base + ["sel", "elist"]),
                shlex.join(base + ["sol", "activate"])]
    if protocol in ("Redfish", "iDRAC", "iLO", "iRMC", "XClarity", "iBMC"):
        root = f"{scheme if scheme in ('http', 'https') else 'https'}://{_host_for_url(host)}" + (
            f":{port}" if port and port not in (80, 443) else "")
        system = system_id or "/redfish/v1/Systems"
        if not system.startswith("/"):
            system = "/" + system
        curl = ["curl", "-sk", "-u", f"{user}:{PASSWORD}"]
        return [shlex.join(curl + [root + system]),
                shlex.join(curl + [root + "/redfish/v1/Managers"]),
                shlex.join(curl + [root + "/redfish/v1/Chassis"])]
    return []


# -- hardware -----------------------------------------------------------------------

def _gib(mb):
    return f"{mb / 1024:.0f} GiB" if isinstance(mb, (int, float)) and mb else None


def _size(n):
    return human_bytes(n) if isinstance(n, (int, float)) and n else None


def _lldp(plugin_data):
    """``{interface name: {switch_system_name, switch_port_id, ...}}`` from processed inspection data."""
    plugin_data = plugin_data or {}
    parsed = dict(plugin_data.get("parsed_lldp") or {})
    for name, iface in (plugin_data.get("all_interfaces") or {}).items():
        if isinstance(iface, dict) and iface.get("lldp_processed") and name not in parsed:
            parsed[name] = iface["lldp_processed"]
    return parsed


def hardware(node, inventory=None, plugin_data=None, ports=()):
    """What the machine is: ``{title, rows, cpu, disks, nics, source}``."""
    props = node.get("properties") or {}
    inv = inventory or {}
    vendor = inv.get("system_vendor") or {}
    firmware = vendor.get("firmware") or {}
    cpu = inv.get("cpu") or {}
    memory = inv.get("memory") or {}
    disks = inv.get("disks") or []
    boot = inv.get("boot") or {}
    manufacturer = vendor.get("manufacturer") or props.get("vendor")
    model = vendor.get("product_name")
    title = " ".join(x for x in (manufacturer, model) if x and x not in ("Unknown", "To be filled by O.E.M."))
    total_disk = sum(d.get("size") or 0 for d in disks if isinstance(d.get("size"), (int, float)))
    cpu_text = " · ".join(str(x) for x in (
        cpu.get("model_name"),
        f"{cpu['count']} logical CPUs" if cpu.get("count") else (f"{props['cpus']} CPUs" if props.get("cpus") else None),
        cpu.get("architecture") or props.get("cpu_arch"),
        f"{float(cpu['frequency']):.0f} MHz" if _number(cpu.get("frequency")) else None,
    ) if x)
    rows = _rows([
        ("manufacturer", manufacturer),
        ("model", model),
        ("serial number", vendor.get("serial_number")),
        ("SKU", vendor.get("sku")),
        ("version", vendor.get("version")),
        ("firmware (BIOS)", " ".join(str(x) for x in (firmware.get("vendor"), firmware.get("version"),
                                                         firmware.get("build_date") and f"({firmware['build_date']})")
                                     if x) or None),
        ("CPU", cpu_text or None),
        ("memory", _gib(memory.get("physical_mb")) or _gib(_int(props.get("memory_mb")))),
        ("disks", f"{len(disks)} · {human_bytes(total_disk)} in all" if disks and total_disk else
         (f"{props['local_gb']} GB root disk (properties)" if props.get("local_gb") else None)),
        ("NICs", len(inv.get("interfaces") or []) or None),
        ("boot mode", boot.get("current_boot_mode") or node.get("boot_mode")),
        ("PXE interface", boot.get("pxe_interface")),
        ("hostname at inspection", inv.get("hostname")),
    ])
    lldp = _lldp(plugin_data)
    links = {(p.get("address") or "").lower(): p for p in ports}
    nics = []
    for iface in sorted(inv.get("interfaces") or [], key=lambda i: i.get("name") or ""):
        mac = (iface.get("mac_address") or "").lower()
        switch = lldp.get(iface.get("name")) or {}
        link = (links.get(mac) or {}).get("local_link_connection") or {}
        nics.append({
            "name": iface.get("name"), "mac": mac or None,
            "ip": ", ".join(x for x in (iface.get("ipv4_address"), iface.get("ipv6_address")) if x) or None,
            "speed": f"{iface['speed_mbps'] / 1000:g} Gb/s" if _number(iface.get("speed_mbps")) else None,
            "hardware": " ".join(x for x in (iface.get("vendor"), iface.get("product")) if x) or None,
            "driver": iface.get("driver") or iface.get("biosdevname"),
            "switch": switch.get("switch_system_name") or link.get("switch_info") or
            switch.get("switch_chassis_id") or link.get("switch_id"),
            "switch_port": switch.get("switch_port_id") or link.get("port_id"),
            "pxe": mac in links and bool(links[mac].get("pxe_enabled")),
            "ironic_port": mac in links,
        })
    disk_rows = [{
        "name": d.get("name"), "model": " ".join(x for x in (d.get("vendor"), d.get("model")) if x) or None,
        "size": _size(d.get("size")),
        "type": None if d.get("rotational") is None else ("HDD" if d["rotational"] else "SSD"),
        "serial": d.get("serial"), "wwn": d.get("wwn"), "hctl": d.get("hctl"), "by_path": d.get("by_path"),
    } for d in disks]
    root = props.get("root_device")
    properties = _rows([
        ("CPUs", props.get("cpus")), ("memory (MiB)", props.get("memory_mb")),
        ("root disk (GB)", props.get("local_gb")), ("CPU architecture", props.get("cpu_arch")),
        ("vendor", props.get("vendor")), ("capabilities", props.get("capabilities")),
        ("root device hints", root),
    ])
    return {"title": title or None, "rows": rows, "properties": properties, "nics": nics, "disks": disk_rows,
            "source": "inspection" if inv else "node properties",
            "cpu_flags": len(cpu.get("flags") or []) or None}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) or (
        isinstance(value, str) and value.replace(".", "", 1).isdigit())


# -- state ----------------------------------------------------------------------------

def badges(node):
    """Status badges ``[{text, status}]`` and the card's overall status class."""
    power, prov = node.get("power_state"), node.get("provision_state")
    out = []
    if prov:
        out.append({"text": prov, "status": PROVISION.get(prov, "info")})
    if node.get("target_provision_state"):
        out.append({"text": f"→ {node['target_provision_state']}", "status": "pending"})
    out.append({"text": power or "power unknown", "status": POWER.get(power, "info")})
    if node.get("target_power_state"):
        out.append({"text": f"→ {node['target_power_state']}", "status": "pending"})
    if node.get("maintenance"):
        out.append({"text": "maintenance", "status": "warn"})
    if node.get("fault"):
        out.append({"text": f"fault: {node['fault']}", "status": "bad"})
    if node.get("retired"):
        out.append({"text": "retired", "status": "off"})
    if node.get("protected"):
        out.append({"text": "protected", "status": "info"})
    statuses = [b["status"] for b in out]
    status = ("bad" if "bad" in statuses else "warn" if "warn" in statuses else
              "pending" if "pending" in statuses else PROVISION.get(prov, "info"))
    return out, status


def list_rows(nodes):
    """Rows for the node list, sorted by name."""
    out = []
    for n in nodes:
        controller = bmc(n)
        node_badges, status = badges(n)
        props = n.get("properties") or {}
        out.append({
            "uuid": n.get("uuid"), "name": n.get("name"), "status": status, "badges": node_badges,
            "power": n.get("power_state"), "provision": n.get("provision_state"),
            "maintenance": bool(n.get("maintenance")), "instance": n.get("instance_uuid"),
            "resource_class": n.get("resource_class"), "conductor": n.get("conductor"),
            "driver": n.get("driver"), "vendor": props.get("vendor"), "bmc": controller,
            "owner": n.get("owner"), "updated": n.get("updated_at"),
            "last_error": n.get("last_error"),
            "search": " ".join(str(x) for x in (n.get("name"), n.get("uuid"), n.get("instance_uuid"),
                                                (controller or {}).get("host"), n.get("resource_class"),
                                                n.get("provision_state"), props.get("vendor")) if x).lower(),
        })
    out.sort(key=lambda r: ((r["name"] or "").lower(), r["uuid"] or ""))
    return out


def totals(rows):
    """``[(provision state, count)]`` most common first, plus maintenance and instance counts."""
    counts = {}
    for r in rows:
        counts[r["provision"] or "unknown"] = counts.get(r["provision"] or "unknown", 0) + 1
    return {"states": sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])),
            "maintenance": sum(r["maintenance"] for r in rows),
            "with_instance": sum(bool(r["instance"]) for r in rows)}


# -- the node card ------------------------------------------------------------------

def _port_rows(ports, groups, networks):
    group_names = {g.get("uuid"): g.get("name") or g.get("address") or (g.get("uuid") or "")[:8] for g in groups}
    out = []
    for p in ports:
        link = p.get("local_link_connection") or {}
        vif = p.get("vif") or {}
        out.append({
            "uuid": p.get("uuid"), "mac": p.get("address"), "pxe": p.get("pxe_enabled"),
            "physnet": p.get("physical_network"), "switch": link.get("switch_info") or link.get("switch_id"),
            "switch_id": link.get("switch_id"), "switch_port": link.get("port_id"),
            "group": group_names.get(p.get("portgroup_uuid")), "category": p.get("category"),
            "smartnic": p.get("is_smartnic"), "name": p.get("name"),
            "vif": vif.get("id"), "network": networks.get(vif.get("network_id")) or vif.get("network_id"),
            "ips": ", ".join(ip.get("ip_address") for ip in vif.get("fixed_ips") or [] if ip.get("ip_address")) or None,
            "vif_status": vif.get("status"),
            "raw": raw_rows(p, skip=frozenset({"vif"})),
        })
    return out


def card(data):
    """The node card's view: header, badges, sections and tables."""
    node = data["node"]
    uuid = node.get("uuid")
    inventory = data.get("inventory")
    controller = bmc(node, inventory)
    hw = hardware(node, inventory, data.get("plugin_data"), data.get("ports") or [])
    node_badges, status = badges(node)
    instance = data.get("instance")
    conductor = data.get("conductor") or {}
    chassis = data.get("chassis") or {}
    networks = data.get("networks") or {}

    state = _rows([
        ("provision state", node.get("provision_state")),
        ("target provision state", node.get("target_provision_state")),
        ("provision updated", node.get("provision_updated_at")),
        ("power state", node.get("power_state")),
        ("target power state", node.get("target_power_state")),
        ("maintenance", node.get("maintenance")),
        ("maintenance reason", node.get("maintenance_reason")),
        ("fault", node.get("fault")),
        ("health", node.get("health")),
        ("retired", node.get("retired") or None), ("retired reason", node.get("retired_reason")),
        ("protected", node.get("protected") or None), ("protected reason", node.get("protected_reason")),
        ("console enabled", node.get("console_enabled")),
        ("automated clean", node.get("automated_clean")),
        ("boot mode", node.get("boot_mode")), ("secure boot", node.get("secure_boot")),
        ("reservation (locked by)", node.get("reservation")),
        ("deploy step", node.get("deploy_step")), ("clean step", node.get("clean_step")),
        ("service step", node.get("service_step")),
        ("inspection started", node.get("inspection_started_at")),
        ("inspection finished", node.get("inspection_finished_at")),
        ("created", node.get("created_at")), ("updated", node.get("updated_at")),
    ])
    identity = _rows([
        ("name", node.get("name")), ("UUID", uuid), ("description", node.get("description")),
        ("resource class", node.get("resource_class")),
        ("traits", node.get("traits")),
        ("owner", node.get("owner")), ("lessee", node.get("lessee")),
        ("conductor group", node.get("conductor_group")),
        ("shard", node.get("shard")),
        ("parent node", node.get("parent_node")),
        ("chassis", node.get("chassis_uuid")), ("chassis description", chassis.get("description")),
        ("allocation", node.get("allocation_uuid")),
    ])
    conductor_rows = _rows([
        ("conductor", node.get("conductor")),
        ("alive", conductor.get("alive")),
        ("conductor group", conductor.get("conductor_group")),
        ("drivers", conductor.get("drivers")),
        ("updated", conductor.get("updated_at")),
    ])
    interfaces = _rows([("driver", node.get("driver"))] +
                       [(f"{name} interface", node.get(f"{name}_interface")) for name in INTERFACES])
    bmc_rows = _rows([
        ("protocol", controller and controller["protocol"]),
        ("address", controller and controller["host"]),
        ("port", controller and controller["port"]),
        ("driver_info field", controller and controller["field"] and
         f"{controller['field']} = {controller['raw']}"),
        ("username", controller and controller["username"]),
        ("system ID", controller and controller["system_id"]),
        ("inspected address", controller and controller["inventory_address"]),
        ("inspected IPv6 address", controller and controller["inventory_v6_address"]),
        ("BMC MAC", controller and controller["mac"]),
        ("management interface", node.get("management_interface")),
        ("power interface", node.get("power_interface")),
        ("console interface", node.get("console_interface")),
    ]) if controller else []
    instance_info = node.get("instance_info") or {}
    deploy = _rows([
        ("image source", instance_info.get("image_source")),
        ("image", instance_info.get("image_url") and "(URL)" or None),
        ("root disk (GB)", instance_info.get("root_gb")), ("swap (MB)", instance_info.get("swap_mb")),
        ("ephemeral (GB)", instance_info.get("ephemeral_gb")),
        ("capabilities", instance_info.get("capabilities")),
        ("traits", instance_info.get("traits")),
        ("display name", instance_info.get("display_name")),
    ])
    commands = [c for c in (
        cli("baremetal", "node", "show", uuid),
        cli("baremetal", "port", "list", "--node", uuid, "--long"),
        cli("baremetal", "port", "group", "list", "--node", uuid, "--long") if data.get("port_groups") else None,
        cli("baremetal", "node", "inventory", "save", uuid),
        cli("baremetal", "node", "bios", "setting", "list", uuid, "--long"),
        cli("baremetal", "node", "history", "list", uuid, "--long"),
        cli("baremetal", "conductor", "show", node.get("conductor")),
        cli("server", "show", node.get("instance_uuid")),
    ) if c]
    raw = [
        ("Node: all fields", raw_rows(node, skip=frozenset({"driver_info", "driver_internal_info", "instance_info",
                                                            "properties", "extra"}))),
        ("driver_info", raw_rows(node.get("driver_info") or {})),
        ("driver_internal_info", raw_rows(node.get("driver_internal_info") or {})),
        ("instance_info", raw_rows(node.get("instance_info") or {})),
        ("properties", raw_rows(node.get("properties") or {})),
        ("extra", raw_rows(node.get("extra") or {})),
    ]
    if inventory:
        raw.append(("Inspection inventory", raw_rows(inventory)))
    if data.get("plugin_data"):
        raw.append(("Inspection plugin data", raw_rows(data["plugin_data"])))
    return {
        "uuid": uuid, "name": node.get("name") or uuid, "status": status, "badges": node_badges,
        "last_error": node.get("last_error"), "maintenance_reason": node.get("maintenance_reason"),
        "hardware": hw, "bmc": controller, "bmc_rows": bmc_rows,
        "instance": instance, "instance_info": deploy,
        "state": state, "identity": identity, "conductor": conductor_rows, "interfaces": interfaces,
        "ports": _port_rows(data.get("ports") or [], data.get("port_groups") or [], networks),
        "port_groups": [{"uuid": g.get("uuid"), "name": g.get("name"), "mac": g.get("address"),
                         "mode": g.get("mode"), "standalone": g.get("standalone_ports_supported"),
                         "properties": g.get("properties"),
                         "vif": (g.get("vif") or {}).get("id")} for g in data.get("port_groups") or []],
        "firmware": data.get("firmware"), "bios": data.get("bios"),
        "volume_connectors": data.get("volume_connectors") or [],
        "volume_targets": data.get("volume_targets") or [],
        "inventory_source": data.get("inventory_source"),
        "commands": commands, "raw": [(title, r) for title, r in raw if r],
        "warnings": list(data.get("warnings") or []), "notes": list(data.get("notes") or []),
    }
