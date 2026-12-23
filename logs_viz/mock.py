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

"""Demo hosts and log lines with the same shapes as :class:`LogBackend` output.

Enabled with ``OSVIZ_MOCK=1``. The documents look like Kolla's fluentd logs
(``Hostname``, ``programname``, ``Payload``). The regular expression is
applied with Python's ``re`` here, an approximation of OpenSearch's Lucene
syntax; an invalid one is rejected with status 400 like OpenSearch would.
"""

import datetime
import re
import time

from osviz import mock_delay

from .backend import ALL_PROGRAMS, DEFAULT_MODE, DEFAULT_RANGE, MARK_END, MARK_START, SearchError, match_hosts
from .config import Config

CONFIG = Config(url="http://opensearch.example.com:9200")

_SERVICES = {
    "ctl-01": ["cinder-scheduler", "neutron-dhcp-agent", "neutron-metadata-agent", "nova-conductor",
               "nova-scheduler"],
    "ctl-02": ["cinder-scheduler", "neutron-dhcp-agent", "neutron-metadata-agent", "nova-conductor",
               "nova-scheduler"],
    "ctl-03": ["cinder-scheduler", "cinder-volume", "nova-conductor", "nova-scheduler"],
    "net-01": ["neutron-l3-agent", "neutron-openvswitch-agent"],
    "net-02": ["neutron-l3-agent", "neutron-openvswitch-agent"],
    **{f"compute-{n:02d}": ["neutron-openvswitch-agent", "nova-compute"] for n in range(1, 9)},
    "gpu-01": ["neutron-openvswitch-agent", "nova-compute"],
    "gpu-02": ["neutron-openvswitch-agent", "nova-compute"],
}
HOSTS = sorted(({"name": name, "role": "hypervisor" if "nova-compute" in s else "control", "services": s}
                for name, s in _SERVICES.items()), key=lambda h: (h["role"] != "control", h["name"]))

_LINES = {
    "control": [
        ("nova-scheduler", "INFO", "Got no allowed hosts after filtering for instance 5e5e5e5e-0002-4000-8000-"
                                   "000000000001 (filters: ComputeFilter, AggregateInstanceExtraSpecsFilter)"),
        ("nova-api", "WARNING", "Failed to compute_task_build_instances: No valid host was found. "
                                "There are not enough hosts available."),
        ("neutron-dhcp-agent", "INFO", "Synchronizing state complete"),
        ("cinder-volume", "ERROR", "Volume 3c3c3c3c-0000-4000-8000-000000000007 failed to schedule: "
                                   "No valid backend was found. Insufficient free space for volume creation"),
        ("haproxy", "INFO", "Server keystone_back/ctl-02 is UP, reason: Layer7 check passed, code: 300"),
        ("rabbit", "WARNING", "closing AMQP connection <0.3345.0> (10.10.0.21:51234 -> 10.10.0.11:5672): "
                              "client unexpectedly closed TCP connection"),
    ],
    "hypervisor": [
        ("nova-compute", "INFO", "Took 4.21 seconds to spawn the instance on the hypervisor."),
        ("nova-compute", "WARNING", "Timeout waiting for [('network-vif-plugged', "
                                    "'7b7b7b7b-0000-4000-8000-000000000003')] for instance"),
        ("libvirtd", "ERROR", "internal error: qemu unexpectedly closed the monitor: "
                              "Cannot allocate memory"),
        ("neutron-openvswitch-agent", "INFO", "Port 7b7b7b7b-0000-4000-8000-000000000003 updated. "
                                              "Details: admin_state_up=True"),
        ("kernel", "ERROR", "EDAC MC0: 1 CE memory read error on CPU_SrcID#0_Ha#0_Chan#1_DIMM#0"),
        ("nova-compute", "INFO", "Final resource view: phys_ram=524288MB used_ram=262144MB vcpus=64 "
                                 "used_vcpus=32"),
    ],
}
_STEP = 240  # seconds between rounds of demo log lines


def _documents(now):
    """A few days of log lines, newest first, timed relative to ``now``."""
    docs, step = [], 0
    for tick in range(4 * 86400 // _STEP):
        for i, host in enumerate(HOSTS):
            if (tick + i) % 3:
                continue
            program, level, message = _LINES[host["role"]][(tick // 3 + i) % 6]
            # i * 7 s stays within one step, so the documents remain newest first.
            ts = now - datetime.timedelta(seconds=tick * _STEP + i * 7)
            step += 1
            docs.append({"_index": f"flog-{ts:%Y.%m.%d}", "_id": f"demo-{step:06d}", "_source": {
                "@timestamp": ts.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "Hostname": host["name"], "programname": program, "log_level": level,
                "Payload": message,
            }})
    return docs


class MockBackend:
    def __init__(self):
        self.searches = []

    def reset(self):
        pass

    def problem(self):
        return None

    def describe(self):
        return CONFIG.describe()

    def hosts(self):
        return {"hosts": [dict(h) for h in HOSTS], "warnings": []}

    def suggest(self, query, limit=20):
        return {"hosts": match_hosts(self.hosts()["hosts"], query, limit), "warnings": []}

    def programs(self):
        return CONFIG.programs

    def search(self, host=None, program=None, pattern=None, start=f"now-{DEFAULT_RANGE}", end="now",
               case_insensitive=True, mode=DEFAULT_MODE):
        time.sleep(mock_delay())
        self.searches.append((host, program, pattern, start, end, case_insensitive, mode))
        if pattern and mode == "text":  # a phrase: the text itself, ignoring case
            pattern, case_insensitive = re.escape(pattern), True
        try:
            regex = re.compile(pattern, re.IGNORECASE if case_insensitive else 0) if pattern else None
        except re.error as exc:
            raise SearchError(f"OpenSearch rejected the search: invalid regular expression ({exc})", 400) from None
        now = datetime.datetime.now(datetime.timezone.utc)
        since, until = _when(start, now), _when(end, now)
        hits = []
        for doc in _documents(now):
            src = doc["_source"]
            ts = datetime.datetime.fromisoformat(src["@timestamp"].replace("Z", "+00:00"))
            if ts < since:
                break
            if ts > until:
                continue
            if host and src["Hostname"].lower() != host.lower():
                continue
            if program and program != ALL_PROGRAMS and not (
                    src["programname"].startswith(program[:-1]) if program.endswith("*")
                    else src["programname"] == program):
                continue
            if regex and not regex.search(src["Payload"]):
                continue
            hits.append({"id": doc["_id"], "index": doc["_index"], "timestamp": src["@timestamp"],
                         "host": src["Hostname"], "program": src["programname"], "message": src["Payload"],
                         "highlight": regex.sub(lambda m: MARK_START + m.group(0) + MARK_END, src["Payload"])
                         if regex else None,
                         "source": src})
        return {"hits": hits[:CONFIG.max_results], "total": len(hits), "total_relation": "eq", "took": 3,
                "warnings": []}


def _when(value, now):
    """``now``, ``now-<n><unit>`` or an ISO timestamp (UTC) as a datetime."""
    if value == "now":
        return now
    if value.startswith("now-"):
        n, unit = int(value[4:-1]), value[-1]
        return now - datetime.timedelta(seconds=n * {"m": 60, "h": 3600, "d": 86400}[unit])
    return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
