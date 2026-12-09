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

"""Static demo data with the same shape as :class:`AddressBackend` output.

Enabled with ``OSVIZ_MOCK=1``. The instances are the instance tool's demo
instances, so their links open there:

* ``10.10.0.15`` or ``203.0.113.40`` (its floating IP): ``web-01``
* ``web-01.cloud.example.com``: resolves to ``10.10.0.15`` and also matches
  the name ``web-01``
* ``10.20.0.8``: the fixed IP of both ``app`` instances, on different networks
* ``app``: two instances share the name
* ``10.10.0.1``: a router interface, not an instance
* regex mode: ``^app$`` or ``^(web|app)`` match the instances above (and
  ``.`` also the extra ``batch-*`` instances, which only regex mode finds)
"""

import time

from instance_viz.mock import _APP_A, _APP_B, _WEB01, PROJECTS
from osviz import mock_delay

from .backend import MODES, InvalidQuery, compile_pattern, name_candidates, parse, regex_matches, sort_instances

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
# Instances only a regex search finds: their addresses are in no lookup table above.
INSTANCES.update({
    f"b0b0b0b0-0000-4000-8000-00000000000{n}": {
        "id": f"b0b0b0b0-0000-4000-8000-00000000000{n}", "name": f"batch-{n:02d}", "status": "ACTIVE",
        "user_id": "u-0002", "project_id": _BATCH, "addresses": [f"10.40.0.{10 + n}"]}
    for n in range(1, 5)})
FIXED = {"10.10.0.15": [_WEB01], "10.30.0.21": [_WEB01], "fd00:10::15": [_WEB01], "10.20.0.8": [_APP_A, _APP_B]}
FLOATING = {"203.0.113.40": _WEB01}
OTHER_PORTS = {"10.10.0.1": ("r0r0r0r0-0000-4000-8000-000000000001", "network:router_interface")}
DNS = {"web-01.cloud.example.com": ["10.10.0.15"], "app.cloud.example.com": ["10.20.0.8"]}


class MockBackend:
    def reset(self):
        pass

    def find(self, query, mode="address"):
        time.sleep(mock_delay())
        if mode not in MODES:
            raise InvalidQuery(f"Unknown search mode {mode!r}.")
        if mode == "regex":
            rx = compile_pattern(query)
            kind, value = "regex", query.strip()
        else:
            kind, value = parse(query)
        result = {"query": query, "kind": kind, "addresses": [], "instances": [], "notes": [], "dns_error": None}
        matches = {}
        if kind == "regex":
            servers = [(sid, inst["name"]) for sid, inst in INSTANCES.items()]
            for sid, _name in regex_matches(rx, servers, result["notes"]):
                matches[sid] = ["name regex"]
        elif kind == "ip":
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
