"""Static demo data with the same shape as :class:`AddressBackend` output.

Enabled with ``OSVIZ_MOCK=1``. The instances are the instance tool's demo
instances, so their links open there:

* ``10.10.0.15`` or ``203.0.113.40`` (its floating IP): ``web-01``
* ``web-01.cloud.example.com``: resolves to ``10.10.0.15`` and also matches
  the name ``web-01``
* ``10.20.0.8``: the fixed IP of both ``app`` instances, on different networks
* ``app``: two instances share the name
* ``10.10.0.1``: a router interface, not an instance
"""

import time

from instance_viz.mock import _APP_A, _APP_B, _WEB01, PROJECTS
from osviz import mock_delay

from .backend import name_candidates, parse, sort_instances

_WEB, _BATCH = list(PROJECTS)
USERS = {"u-0001": "alice", "u-0002": "bob"}

INSTANCES = {
    _WEB01: {"id": _WEB01, "name": "web-01", "status": "ACTIVE", "user_id": "u-0001", "project_id": _WEB,
             "addresses": ["10.10.0.15", "10.30.0.21", "203.0.113.40", "fd00:10::15"]},
    _APP_A: {"id": _APP_A, "name": "app", "status": "ACTIVE", "user_id": "u-0001", "project_id": _WEB,
             "addresses": ["10.20.0.8"]},
    _APP_B: {"id": _APP_B, "name": "app", "status": "SHUTOFF", "user_id": "u-0002", "project_id": _BATCH,
             "addresses": ["10.20.0.8"]},
}
FIXED = {"10.10.0.15": [_WEB01], "10.30.0.21": [_WEB01], "fd00:10::15": [_WEB01], "10.20.0.8": [_APP_A, _APP_B]}
FLOATING = {"203.0.113.40": _WEB01}
OTHER_PORTS = {"10.10.0.1": ("r0r0r0r0-0000-4000-8000-000000000001", "network:router_interface")}
DNS = {"web-01.cloud.example.com": ["10.10.0.15"], "app.cloud.example.com": ["10.20.0.8"]}


class MockBackend:
    def reset(self):
        pass

    def find(self, query):
        time.sleep(mock_delay())
        kind, value = parse(query)
        result = {"query": query, "kind": kind, "addresses": [], "instances": [], "notes": [], "dns_error": None}
        matches = {}
        if kind == "ip":
            result["addresses"] = [value]
        elif value.lower() in DNS:
            result["addresses"] = list(DNS[value.lower()])
        else:
            result["dns_error"] = f"DNS: {value!r} did not resolve (Name or service not known)."
        for address in result["addresses"]:
            for sid in FIXED.get(address, []):
                matches.setdefault(sid, []).append(f"fixed IP {address}")
            if address in FLOATING:
                matches.setdefault(FLOATING[address], []).append(f"floating IP {address}")
            if address in OTHER_PORTS:
                port, owner = OTHER_PORTS[address]
                result["notes"].append(f"{address} is on port {port}, which is not an instance's "
                                       f"(device owner: {owner}).")
        if kind == "dns":
            names = [n.lower() for n in name_candidates(value)]
            for sid, inst in INSTANCES.items():
                if inst["name"].lower() in names and "name" not in matches.get(sid, []):
                    matches.setdefault(sid, []).append("name")
        for sid, reasons in matches.items():
            inst = INSTANCES[sid]
            result["instances"].append({**inst, "user_name": USERS.get(inst["user_id"]),
                                        "project_name": PROJECTS.get(inst["project_id"]),
                                        "matched_by": reasons})
        result["instances"] = sort_instances(result["instances"])
        return result
