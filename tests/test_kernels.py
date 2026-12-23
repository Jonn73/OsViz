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

"""Kernel version history (osviz.kernel_history) and kernel versions in the usage tool."""

import json
import os
import re

import pytest

from osviz import create_app
from osviz.kernel_history import KernelHistory, changed, view
from osviz.snmp import KernelProbe, SnmpError, parse
from usage_viz.mock import MockBackend

from .conftest import FakeClient

DESCR = "Linux c1 {} #1-Ubuntu SMP x86_64"


def test_history_records_versions_and_last_seen(tmp_path):
    h = KernelHistory(str(tmp_path / "state"))
    h.record({"c1": ("6.8.0-45-generic", DESCR.format("6.8.0-45-generic"))}, 100.0)
    h.record({"c1": ("6.8.0-45-generic", DESCR.format("6.8.0-45-generic"))}, 200.0)
    assert h.get("c1") == [{"kernel": "6.8.0-45-generic", "sys_descr": DESCR.format("6.8.0-45-generic"),
                            "first_seen": 100.0, "last_seen": 200.0}]
    h.record({"c1": ("6.8.0-48-generic", DESCR.format("6.8.0-48-generic")), "c2": (None, "Cisco IOS")}, 300.0)
    entries = h.get("c1")
    assert [(e["kernel"], e["first_seen"], e["last_seen"]) for e in entries] == [
        ("6.8.0-45-generic", 100.0, 200.0), ("6.8.0-48-generic", 300.0, 300.0)]
    assert changed(entries) and not changed(h.get("c2")) and h.get("nope") == []

    # Kept in a file every worker shares (and a new process reads), owner-only.
    assert KernelHistory(str(tmp_path / "state")).get("c1") == entries
    path = tmp_path / "state" / "kernel-history.json"
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert json.loads(path.read_text())["version"] == 1


def test_history_back_to_an_older_version_is_a_new_entry(tmp_path):
    h = KernelHistory(str(tmp_path))
    for at, k in ((1.0, "a"), (2.0, "b"), (3.0, "a")):
        h.record({"c1": (k, None)}, at)
    assert [e["kernel"] for e in h.get("c1")] == ["a", "b", "a"]


def test_history_view_newest_first():
    v = view([{"kernel": "old", "sys_descr": None, "first_seen": 0, "last_seen": 86400},
              {"kernel": None, "sys_descr": "Cisco IOS", "first_seen": 86401, "last_seen": 86401}])
    assert [(e["kernel"], e["current"]) for e in v] == [("Cisco IOS", True), ("old", False)]
    assert v[1]["last_seen"] == "1970-01-02 00:00 UTC"


def test_unusable_directory_keeps_history_in_memory(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    h = KernelHistory(str(blocker / "state"))
    h.record({"c1": ("k", None)}, 1.0)
    assert h.get("c1")[0]["kernel"] == "k"
    assert "kept in memory" in h.problem()


def test_unreadable_history_file_is_ignored(tmp_path):
    (tmp_path / "kernel-history.json").write_text("{not json")
    h = KernelHistory(str(tmp_path))
    assert h.all() == {}
    h.record({"c1": ("k", None)}, 1.0)
    assert h.get("c1")[0]["kernel"] == "k"


class _Config:
    path = "/etc/osviz/snmp.yaml"

    def load(self):
        return parse({"community": "x", "cache_seconds": 600})


def test_probe_records_new_answers_only(tmp_path):
    history = KernelHistory(str(tmp_path))
    replies = {"10.0.0.1": DESCR.format("6.8.0-45-generic"), "10.0.0.2": SnmpError("no answer")}
    now = [1000.0]
    probe = KernelProbe(_Config(), query=lambda hosts, *a, **kw: {h: replies[h] for h in hosts},
                        history=history, clock=lambda: 0.0, wall=lambda: now[0])
    hvs = [{"id": "a", "host_ip": "10.0.0.1", "hypervisor_hostname": "c1"},
           {"id": "b", "host_ip": "10.0.0.2", "hypervisor_hostname": "c2"}]
    out = probe.lookup(hvs)
    assert out["results"]["a"]["history"] == history.get("c1") and len(history.get("c1")) == 1
    assert out["results"]["b"]["history"] == [] and history.get("c2") == []   # failures aren't recorded
    now[0] = 2000.0
    probe.lookup(hvs)    # answered from the probe's cache: not a new discovery
    assert history.get("c1")[0]["last_seen"] == 1000.0


def test_aggregates_page_shows_changed_kernel_and_history():
    from aggregate_viz.mock import MockBackend as AggMock

    client = create_app(backends={"aggregates": AggMock()}, tools=["aggregates"]).test_client()
    html = client.get("/aggregates/").get_data(as_text=True)
    assert 'class="badge b-warn" title="Previously 6.8.0-45-generic' in html
    assert "Kernel history" in html and "6.8.0-40-generic" in html


# ---------------------------------------------------------------------------
# Usage tool
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    return create_app(backends={"usage": MockBackend()}, tools=["usage"]).test_client()


def test_all_hypervisors_tab(client):
    html = client.get("/usage/").get_data(as_text=True)
    assert 'href="/usage/hypervisors">All hypervisors</a>' in html
    html = client.get("/usage/hypervisors").get_data(as_text=True)
    names = re.findall(r'data-title="([^"]+)"', html)
    assert names == sorted(names) and len(names) == 7
    # Aggregates (several for gpu-02), instances and vCPUs used.
    row = html[html.index('data-title="gpu-02.example.com"'):]
    row = row[:row.index("</tr>")]
    assert ">gpu-a100</a>" in row and ">maintenance</a>" in row
    assert re.search(r'data-sort="1">1</td>\s*<td class="num" data-sort="16">16</td>', row)
    # Kernel, history when it changed, the down host's last known version.
    assert html.count('class="tag tag-warn">changed</span>') >= 2
    assert "from 6.8.0-45-generic, last seen" in html
    assert "last reported 5.15.0-122-generic" in html


def test_kernel_filter(client):
    html = client.get("/usage/hypervisors?kernel=6.8.0-48-generic").get_data(as_text=True)
    assert len(re.findall(r'data-title="', html)) == 4
    assert '<option value="6.8.0-48-generic" selected>6.8.0-48-generic (4)</option>' in html
    assert '<option value="5.15.0-125-generic">5.15.0-125-generic (1)</option>' in html
    html = client.get("/usage/hypervisors?kernel=-").get_data(as_text=True)
    assert re.findall(r'data-title="([^"]+)"', html) == ["gpu-02.example.com"]
    # An unknown version shows every hypervisor.
    assert len(re.findall(r'data-title="', client.get("/usage/hypervisors?kernel=9.9").get_data(as_text=True))) == 7


def test_empty_hypervisors_filter(client):
    html = client.get("/usage/hypervisors?empty=1").get_data(as_text=True)
    names = re.findall(r'data-title="([^"]+)"', html)
    assert "compute-03.example.com" in names and "compute-02.example.com" not in names
    assert 'name="empty" value="1" data-autosubmit checked' in html
    assert f"Only empty hypervisors ({len(names)})" in html
    assert 'href="/usage/hypervisors.csv?empty=1"' in html
    # Combined with the kernel filter: gpu-02 (no version) runs an instance.
    html = client.get("/usage/hypervisors?empty=1&kernel=-").get_data(as_text=True)
    assert not re.findall(r'data-title="', html) and "No empty hypervisor runs this kernel version." in html


def test_hypervisors_csv_export(client):
    import csv
    import io

    r = client.get("/usage/hypervisors.csv")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    assert r.headers["Content-Disposition"] == 'attachment; filename="hypervisors.csv"'
    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert len(rows) == 7 and [x["hypervisor"] for x in rows] == sorted(x["hypervisor"] for x in rows)
    gpu = next(x for x in rows if x["hypervisor"] == "gpu-02.example.com")
    assert gpu["instances"] == "1" and gpu["vcpus_used"] == "16" and gpu["kernel"] == ""
    assert gpu["aggregates"] == "gpu-a100; maintenance"
    # The same filters as the page.
    r = client.get("/usage/hypervisors.csv?empty=1&kernel=6.8.0-45-generic")
    assert 'filename="hypervisors-empty-kernel-6.8.0-45-generic.csv"' in r.headers["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert [(x["hypervisor"], x["instances"], x["disabled_reason"]) for x in rows] == [
        ("compute-03.example.com", "0", "Memory DIMM replacement, ticket OPS-4412")]


def test_kernel_versions_sort_numerically():
    from usage_viz.model import version_key

    assert sorted(["6.8.0-48-generic", "6.8.0-9-generic", "5.15.0-125-generic"], key=version_key) == [
        "5.15.0-125-generic", "6.8.0-9-generic", "6.8.0-48-generic"]


def test_kernel_in_aggregate_list_and_panel(client):
    assert "kernel 6.8.0-48-generic" in client.get("/usage/aggregates/ssd-hosts").get_data(as_text=True)
    html = client.get("/usage/hypervisors/compute-02-example-com/panel").get_data(as_text=True)
    assert "Kernel history" in html and "6.8.0-40-generic" in html


def test_without_snmp_no_kernel_column():
    class NoSnmp(MockBackend):
        def cached(self):
            snap = super().cached()
            for hv in snap.hypervisors:
                hv.kernel_address = hv.kernel = hv.sys_descr = hv.kernel_error = None
                hv.kernel_history = []
            return snap

    client = create_app(backends={"usage": NoSnmp()}, tools=["usage"]).test_client()
    html = client.get("/usage/hypervisors").get_data(as_text=True)
    assert "SNMP is not configured" in html and 'name="kernel"' not in html


def test_collect_sets_kernels_and_cache_keeps_them(tmp_path):
    pytest.importorskip("openstack")
    from usage_viz.backend import UsageBackend, load_cache, save_cache

    from .test_usage import fake_conn

    conn, _ = fake_conn()
    for h in conn.compute.hypervisors(details=True):
        h.host_ip = "10.0.0.1" if h.name == "c1.example.com" else None
        if h.name == "ironic-node-1":
            h.hypervisor_type = "ironic"
    history = KernelHistory(str(tmp_path / "state"))
    asked = []

    def query(hosts, *a, **kw):
        asked.extend(hosts)
        return {h: DESCR.format("6.8.0-48-generic") if h == "10.0.0.1" else SnmpError("no answer") for h in hosts}

    probe = KernelProbe(_Config(), query=query, history=history)
    b = UsageBackend(FakeClient(conn), cache_dir=str(tmp_path), probe=probe)
    snap = b.snapshot()
    hvs = {h.name: h for h in snap.hypervisors}
    assert hvs["c1.example.com"].kernel == "6.8.0-48-generic" and hvs["c1.example.com"].host_ip == "10.0.0.1"
    assert hvs["c2.example.com"].kernel_error == "no answer"
    assert hvs["ironic-node-1"].kernel_address is None and "ironic-node-1" not in asked
    assert len(hvs["c1.example.com"].kernel_history) == 1 and snap.kernels_known
    assert snap.kernel_versions() == [("6.8.0-48-generic", 1)]

    path = str(tmp_path / "copy.json")
    save_cache(path, snap)
    again = {h.name: h for h in load_cache(path, snap.cloud, snap.region).hypervisors}
    assert again["c1.example.com"].kernel_history == hvs["c1.example.com"].kernel_history

