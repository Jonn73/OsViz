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

"""The OpenStack data every tool shares (osviz.shared) and the shared SNMP cache."""

import json
import os
from types import SimpleNamespace as NS

import pytest

from osviz import create_app, data_age
from osviz.shared import SharedData, for_client
from osviz.snmp import KernelProbe, parse

from .conftest import FakeClient

pytest.importorskip("openstack")


def _fake():
    from .test_usage import fake_conn

    conn, calls = fake_conn()
    calls["hypervisors"] = calls["aggregates"] = 0
    hypervisors, aggregates = conn.compute.hypervisors, conn.compute.aggregates

    def count(name, fn):
        def wrapped(**q):
            calls[name] += 1
            return fn(**q)
        return wrapped

    conn.compute.hypervisors = count("hypervisors", hypervisors)
    conn.compute.aggregates = count("aggregates", aggregates)
    conn.compute.services = lambda **q: []
    return conn, calls


def test_every_tool_uses_the_same_fetch():
    from aggregate_viz.backend import AggregateBackend
    from flavor_viz.backend import FlavorBackend
    from resource_viz.backend import ResourceBackend
    from usage_viz.backend import UsageBackend

    conn, calls = _fake()
    client = FakeClient(conn)
    usage = UsageBackend(client)
    snap = usage.snapshot()   # the usage collection fetches every dataset once
    assert calls["hypervisors"] == calls["aggregates"] == calls["servers"] == 1
    placement = calls["placement"]

    agg = AggregateBackend(client).inventory()
    flav = FlavorBackend(client).inventory()
    res = ResourceBackend(client).inventory()
    listing = ResourceBackend(client).instances("c2")
    assert calls["hypervisors"] == calls["aggregates"] == calls["servers"] == calls["flavors"] == 1
    assert calls["placement"] == placement
    assert {h["hypervisor_hostname"] for h in agg["hypervisors"]} == {h.name for h in snap.hypervisors}
    assert flav["instance_counts"]["total"] == 6 and len(res["providers"]) == 3
    assert [s["name"] for s in listing["servers"]] == ["db-1"]
    assert agg["fetched_at"] >= snap.collected_at

    # Another worker (another client and store, the same cache directory) reuses the files.
    other = AggregateBackend(FakeClient(conn)).inventory()
    assert calls["hypervisors"] == 1 and other["hypervisors"] == agg["hypervisors"]

    # A refresh fetches what that tool uses afresh, and the others see the new copy.
    AggregateBackend(client).inventory(refresh=True)
    assert calls["hypervisors"] == calls["aggregates"] == 2 and calls["servers"] == 1
    assert ResourceBackend(client).inventory()["fetched_at"] <= AggregateBackend(client).inventory()["fetched_at"]
    assert calls["hypervisors"] == 2


def test_backends_of_one_client_share_one_store():
    client = FakeClient(NS())
    assert for_client(client) is for_client(client)


def test_datasets_expire_and_failures_are_not_cached(tmp_path):
    now = [1000.0]
    fetched = []

    def fetch(conn):
        fetched.append(now[0])
        if conn.fail:
            raise RuntimeError("nova down")
        return [len(fetched)], ["a warning"]

    conn = NS(fail=False)
    store = SharedData(FakeClient(conn), cache_dir=str(tmp_path), ttl=15, clock=lambda: now[0],
                       fetchers={"things": fetch})
    first = store.get("things")
    assert (first.value, first.fetched_at, first.warnings) == ([1], 1000.0, ["a warning"])
    assert store.get("things").value == [1] and store.peek("things").value == [1]
    path = store.path("test-cloud", None, "things")
    assert oct(os.stat(path).st_mode & 0o777) == "0o600" and json.load(open(path))["value"] == [1]

    assert store.get("things", since=1000.5).value == [2]   # a refresh
    now[0] += 16 * 60
    assert store.peek("things") is None
    conn.fail = True
    with pytest.raises(RuntimeError):
        store.get("things")
    assert json.load(open(path))["value"] == [2]            # the failure replaced nothing
    conn.fail = False
    assert store.get("things").value == [4]

    # Another cloud doesn't see this one's data.
    elsewhere = SharedData(FakeClient(conn, cloud="other"), cache_dir=str(tmp_path), fetchers={"things": fetch})
    assert elsewhere.peek("things") is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_unusable_directory_keeps_datasets_in_memory(tmp_path):
    locked = tmp_path / "ro"
    locked.mkdir()
    locked.chmod(0o555)
    fetched = []
    try:
        store = SharedData(FakeClient(NS()), cache_dir=str(locked / "cache"),
                           fetchers={"things": lambda conn: (fetched.append(1) or ["x"], [])})
        first = store.get("things")
        assert store.get("things") is first and len(fetched) == 1
        assert "can't be used" in first.warnings[0]
    finally:
        locked.chmod(0o755)


def test_pages_say_how_old_the_data_is_and_refresh():
    from aggregate_viz.mock import MockBackend

    backend = MockBackend()
    client = create_app(backends={"aggregates": backend}, tools=["aggregates"]).test_client()
    html = client.get("/aggregates/").get_data(as_text=True)
    assert "OpenStack data from <time" in html and 'href="/aggregates/?refresh=1"' in html
    first = backend.fetched_at
    r = client.get("/aggregates/?refresh=1")
    assert r.status_code == 302 and r.headers["Location"] == "/aggregates/"
    assert backend.fetched_at >= first

    from resource_viz.mock import MockBackend as ResourceMock

    client = create_app(backends={"resources": ResourceMock()}, tools=["resources"]).test_client()
    r = client.get("/resources/?filter=gpu&refresh=1")
    assert r.status_code == 302 and r.headers["Location"] == "/resources/?filter=gpu"


def test_data_age():
    assert data_age(None) == (None, None)
    assert data_age(60, now=90) == ("1970-01-01 00:01:00 UTC", "just now")
    assert data_age(60, now=660)[1] == "10 min ago" and data_age(60, now=3960)[1] == "1 h 5 min ago"


# ---------------------------------------------------------------------------
# SNMP answers, shared by every tool and worker
# ---------------------------------------------------------------------------


class _Config:
    path = "/etc/osviz/snmp.yaml"

    def __init__(self, community="x"):
        self.community = community

    def load(self):
        return parse({"community": self.community, "cache_seconds": 600})


HVS = [{"id": "a", "host_ip": "10.0.0.1", "hypervisor_hostname": "c1"}]


def test_snmp_answers_are_shared_between_workers(tmp_path):
    asked = []

    def query(hosts, *a, **kw):
        asked.extend(hosts)
        return {h: "Linux c1 6.8.0-48-generic #1 SMP x86_64" for h in hosts}

    def probe(config):
        return KernelProbe(config, query=query, cache_dir=str(tmp_path))

    assert probe(_Config()).lookup(HVS)["results"]["a"]["kernel"] == "6.8.0-48-generic"
    assert probe(_Config()).lookup(HVS)["results"]["a"]["kernel"] == "6.8.0-48-generic"  # another worker
    assert asked == ["10.0.0.1"]
    data = json.load(open(tmp_path / "snmp-kernels.json"))
    assert len(data["key"]) == 64 and set(data) == {"key", "hosts"}   # a hash, never the community
    probe(_Config("changed")).lookup(HVS)   # other settings: asked again
    assert asked == ["10.0.0.1", "10.0.0.1"]


def test_every_tool_gets_the_same_probe():
    from aggregate_viz.backend import AggregateBackend
    from usage_viz.backend import UsageBackend

    client = FakeClient(NS())
    assert AggregateBackend(client).probe is UsageBackend(client).probe is KernelProbe.shared()
