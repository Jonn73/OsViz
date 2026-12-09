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

import json
import os
import re
import time
from types import SimpleNamespace as NS

import pytest

from osviz import create_app
from usage_viz import fmt
from usage_viz.mock import MockBackend, build_snapshot
from usage_viz.model import NO_TYPE, UNASSIGNED, Aggregate, assign_slugs, group_by_flavor

from .conftest import FakeClient

exceptions = pytest.importorskip("openstack.exceptions")


# ---------------------------------------------------------------------------
# A fake SDK connection shaped like the calls hypervisor_usage.py makes
# ---------------------------------------------------------------------------


class _Res(NS):
    """An SDK-like resource: ``to_dict()`` gives the API's key names (see osviz.client.to_plain)."""

    API = {}

    def to_dict(self, **_):
        return {self.API.get(k, k): v for k, v in vars(self).items()}


class _Hv(_Res):
    API = {"name": "hypervisor_hostname", "service_details": "service"}


class _Server(_Res):
    API = {"hypervisor_hostname": "OS-EXT-SRV-ATTR:hypervisor_hostname", "compute_host": "OS-EXT-SRV-ATTR:host",
           "project_id": "tenant_id", "launched_at": "OS-SRV-USG:launched_at"}


class _Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.headers, self.reason, self.url = {}, "", ""
        self.text = json.dumps(body)

    def json(self):
        return self._body


def _hv(hid, name, host, state="up", status="enabled"):
    return _Hv(id=hid, name=name, service_details={"host": host}, hypervisor_type="QEMU",
               state=state, status=status)


def _server(sid, name, flavor, hv=None, host=None, status="ACTIVE", project="p1"):
    return _Server(id=sid, name=name, status=status, flavor=flavor, hypervisor_hostname=hv, compute_host=host,
                   project_id=project, launched_at="2026-09-01T10:00:00.000000")


def fake_conn(projects_fail=False, placement_fail=False):
    calls = {"servers": 0, "flavors": 0, "placement": 0}
    hypervisors = [
        _hv("rp-1", "c1.example.com", "c1"),              # Placement match by UUID
        _hv("not-a-uuid", "c2.example.com", "c2"),        # matched by name instead
        _hv("rp-3", "ironic-node-1", "ironic", state="down"),  # no VCPU inventory
        _hv("rp-4", "c4.example.com", "c4"),              # no resource provider at all
    ]
    providers = [{"uuid": "rp-1", "name": "c1.example.com"}, {"uuid": "rp-2", "name": "c2.example.com"},
                 {"uuid": "rp-3", "name": "ironic-node-1"}]
    inventories = {"rp-1": {"VCPU": {"total": 8, "reserved": 2, "allocation_ratio": 1.0}},
                   "rp-2": {"VCPU": {"total": 32, "reserved": 0, "allocation_ratio": 4.0}}}

    def placement_get(path, microversion=None):
        calls["placement"] += 1
        if placement_fail:
            return _Response(503, {"errors": [{"detail": "placement down"}]})
        if path == "/resource_providers":
            return _Response(200, {"resource_providers": providers})
        uuid = path.split("/")[2]
        if path.endswith("/inventories"):
            return _Response(200, {"inventories": inventories.get(uuid, {})})
        return _Response(200, {"usages": {}})

    def flavors(**query):
        calls["flavors"] += 1
        return [_Res(id="f-old", name="m1.small", vcpus=1, ram=2048, disk=20)]

    embedded = {"original_name": "m1.large", "vcpus": 4, "ram": 8192, "disk": 80}

    def servers(**query):
        assert query == {"details": True, "all_projects": True}
        calls["servers"] += 1
        return [
            _server("s1", "web-1", embedded, hv="c1.example.com"),
            _server("s2", "web-2", embedded, hv="c1.example.com"),     # 8 vCPUs > limit 6
            _server("s3", "db-1", {"id": "f-old"}, hv=None, host="c2"),  # matched via the single hv on c2
            _server("s4", "db-2", {"id": "f-old"}, hv="c2.example.com"),
            _server("s5", "gone", {"id": "f-deleted"}, hv="c4.example.com"),
            _server("s6", "never", embedded, status="ERROR"),            # unplaced
        ]

    def projects():
        if projects_fail:
            raise exceptions.SDKException("403")
        return [NS(id="p1", name="web-team")]

    conn = NS(
        identity=NS(projects=projects),
        compute=NS(hypervisors=lambda **query: hypervisors, servers=servers, flavors=flavors,
                   get_flavor_access=lambda flavor_id: [],
                   aggregates=lambda: [_Res(name="b-agg", availability_zone="nova", hosts=["c2", "c1", "ghost"]),
                                       _Res(name="a-agg", availability_zone=None, hosts=["c1"])]),
        placement=NS(get=placement_get),
    )
    return conn, calls


def shared(conn):
    """The shared datasets for a fake connection (the usage collection reads them)."""
    from osviz.shared import SharedData

    return SharedData(FakeClient(conn))


def test_collect_matches_the_original_report():
    from usage_viz.backend import collect

    conn, calls = fake_conn()
    warnings = []
    aggregates, unplaced, fetched_at = collect(shared(conn), warnings.append)
    assert fetched_at <= time.time()

    assert [a.name for a in aggregates] == ["a-agg", "b-agg", UNASSIGNED]
    assert aggregates[-1].synthetic and [h.name for h in aggregates[-1].hypervisors] == [
        "c4.example.com", "ironic-node-1"]
    b = aggregates[1]
    assert [h.name for h in b.hypervisors] == ["c1.example.com", "c2.example.com"]
    c1, c2 = b.hypervisors
    assert (c1.vcpus_physical, c1.cpu_allocation_ratio, c1.vcpus_used, c1.over_vcpu_limit) == (6, 1.0, 8, True)
    assert (c2.vcpu_limit, c2.vcpus_used, c2.over_vcpu_limit) == (128.0, 2, False)
    assert [i.name for i in c2.instances] == ["db-1", "db-2"]
    assert c2.instances[0].flavor_name == "m1.small" and c2.instances[0].project_name == "web-team"
    assert calls["flavors"] == 1  # old clouds' flavour IDs: one flavour listing
    ironic = next(h for h in aggregates[-1].hypervisors if h.name == "ironic-node-1")
    assert ironic.vcpu_limit is None and not ironic.over_vcpu_limit
    c4 = aggregates[-1].hypervisors[0]
    assert c4.instances[0].flavor_name == "f-deleted (deleted)" and c4.instances[0].vcpus is None
    assert [i.name for i in unplaced] == ["never"]
    assert any("'ghost'" in w for w in warnings)
    assert any("c4.example.com" in w and "resource provider" in w for w in warnings)


def test_collect_degrades_without_projects_or_placement():
    from usage_viz.backend import collect

    conn, _ = fake_conn(projects_fail=True, placement_fail=True)
    warnings = []
    aggregates, _, _ = collect(shared(conn), warnings.append)
    hvs = {h.name: h for a in aggregates for h in a.hypervisors}
    assert all(h.vcpu_limit is None for h in hvs.values())
    assert hvs["c1.example.com"].instances[0].project_name == ""
    assert len(warnings) == 3  # projects, placement, ghost host


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


@pytest.fixture
def backend(tmp_path):
    from usage_viz.backend import UsageBackend

    conn, calls = fake_conn()
    b = UsageBackend(FakeClient(conn), cache_dir=str(tmp_path), ttl_minutes=15)
    return b, calls, tmp_path


def test_cache_is_shared_and_refreshable(backend):
    b, calls, tmp_path = backend
    first = b.snapshot()
    assert calls["servers"] == 1 and not first.from_cache
    path = b.cache_path("test-cloud", None)
    assert os.path.exists(path) and oct(os.stat(path).st_mode & 0o777) == "0o600"

    # A second worker (new backend, same cache dir) reuses the file.
    from usage_viz.backend import UsageBackend

    other = UsageBackend(FakeClient(fake_conn()[0]), cache_dir=str(tmp_path))
    again = other.snapshot()
    assert again.from_cache and [a.slug for a in again.aggregates] == ["a-agg", "b-agg", "unassigned"]
    assert again.aggregates[1].hypervisors[0].over_vcpu_limit
    assert again.warnings == first.warnings and again.warnings

    assert b.snapshot() is b.snapshot()  # unchanged file: parsed once
    assert calls["servers"] == 1
    b.snapshot(refresh=True)
    assert calls["servers"] == 2


def test_cache_expiry_and_cloud_mismatch(backend):
    import json

    b, calls, _ = backend
    b.snapshot()
    path = b.cache_path("test-cloud", None)
    data = json.load(open(path))
    data["collected_at"] -= 16 * 60
    json.dump(data, open(path, "w"))
    b.snapshot()
    assert calls["servers"] == 1  # rebuilt from the shared datasets, which are still fresh
    _age_shared(16 * 60)
    data = json.load(open(path))
    data["collected_at"] -= 16 * 60
    json.dump(data, open(path, "w"))
    b.snapshot()
    assert calls["servers"] == 2  # expired

    b.ttl_minutes = 0  # never expires
    data = json.load(open(path))
    data["collected_at"] -= 10 * 24 * 3600
    json.dump(data, open(path, "w"))
    assert b.snapshot().from_cache and calls["servers"] == 2

    data["cloud"] = "other"
    json.dump(data, open(path, "w"))
    _age_shared(16 * 60)
    b.ttl_minutes = 15
    b.snapshot()
    assert calls["servers"] == 3  # cache for another cloud is ignored


def _age_shared(seconds):
    """Make every shared dataset look ``seconds`` older."""
    from osviz.shared import default_cache_dir

    directory = default_cache_dir()
    for name in os.listdir(directory):
        if name.startswith("shared-") and name.endswith(".json"):
            path = os.path.join(directory, name)
            data = json.load(open(path))
            data["fetched_at"] -= seconds
            json.dump(data, open(path, "w"))


def test_unreadable_cache_is_ignored(backend):
    b, calls, _ = backend
    path = b.cache_path("test-cloud", None)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write("{not json")
    assert not b.snapshot().from_cache and calls["servers"] == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_unwritable_cache_dir_falls_back_to_memory(tmp_path, caplog):
    from usage_viz.backend import UsageBackend, cache_problem

    locked = tmp_path / "ro"
    locked.mkdir()
    locked.chmod(0o555)
    cache_dir = locked / ".cache" / "osviz"  # like /opt/osviz/.cache under ProtectSystem
    conn, calls = fake_conn()
    try:
        assert "can't be used by user" in cache_problem(str(cache_dir))
        b = UsageBackend(FakeClient(conn), cache_dir=str(cache_dir))
        assert "OSVIZ_CACHE_DIR" in caplog.text  # logged at startup with the fix
        first = b.snapshot()
        assert any("can't be used" in w for w in first.warnings)
        assert b.snapshot() is first and calls["servers"] == 1  # cached in memory
        b.snapshot(refresh=True)
        assert calls["servers"] == 2
    finally:
        locked.chmod(0o755)
    assert cache_problem(str(tmp_path / "fine")) is None


# ---------------------------------------------------------------------------
# Model helpers
# ---------------------------------------------------------------------------


def test_group_by_flavor_and_slugs():
    snap = build_snapshot()
    types = group_by_flavor(snap)
    assert [t.name for t in types] == ["c2", "g1", "m1", NO_TYPE]
    assert [f.name for f in types[2].flavors] == ["m1.small", "m1.medium", "m1.large", "m1.xlarge"]
    assert types[-1].slug == "no-type"
    assert sum(len(t.instances) for t in types) == sum(len(h.instances) for h in snap.hypervisors) + len(snap.unplaced)

    aggs = [Aggregate("A B", None, []), Aggregate("a-b", None, []), Aggregate("a_b", None, [])]
    assign_slugs(aggs)
    assert [a.slug for a in aggs] == ["a-b", "a-b-2", "a-b-3"]


def test_formatting():
    assert fmt.ram(8192) == "8 GiB" and fmt.ram(1536) == "1,536 MiB" and fmt.ram(None) == "–"
    assert fmt.limit(16.0) == "16" and fmt.limit(12.5) == "12.5"
    assert fmt.launched("2024-05-01T12:34:56.000000") == "2024-05-01 12:34 UTC"
    assert fmt.age(30) == "just now" and fmt.age(600) == "10 min ago" and fmt.age(5 * 3600) == "5 hours ago"


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    return create_app(backends={"usage": MockBackend()}, tools=["usage"]).test_client()


def test_index_page(client):
    html = client.get("/usage/").get_data(as_text=True)
    links = re.findall(r'href="/usage/aggregates/([^"]+)"', html)
    assert links == ["gpu-a100", "maintenance", "ssd-hosts", "unassigned"]
    assert html.count('class="special"') == 1
    assert "3 instance(s)" in html and "/usage/unplaced" in html
    assert "Refresh now" in html and 'action="/usage/refresh"' in html
    assert "1 warning while collecting" in html


def test_aggregate_page_shades_oversubscribed(client):
    html = client.get("/usage/aggregates/ssd-hosts").get_data(as_text=True)
    assert html.count('<details class="hv over"') == 1
    assert 'title="Oversubscribed: 20 vCPUs allocated, limit 16"' in html
    assert "vCPU limit 16 (16 × 1)" in html
    assert client.get("/usage/aggregates/nope").status_code == 404
    unassigned = client.get("/usage/aggregates/unassigned").get_data(as_text=True)
    assert "hypervisors in no aggregate" in unassigned


def test_unplaced_and_flavor_pages(client):
    html = client.get("/usage/unplaced").get_data(as_text=True)
    assert re.findall(r'data-name="([^"]+)"', html) == ["error", "shelved_offloaded"]
    flavors = client.get("/usage/flavors").get_data(as_text=True)
    assert 'href="/usage/flavors/m1#size-3"' in flavors
    m1 = client.get("/usage/flavors/m1").get_data(as_text=True)
    assert m1.count('<details class="flavor" id="size-') == 4
    assert '<option value="ACTIVE">ACTIVE</option>' in m1
    assert client.get("/usage/flavors/nope").status_code == 404


def test_refresh_redirects_only_within_the_tool(client):
    from urllib.parse import parse_qs, urlsplit

    for target, expected in [("/usage/unplaced", "/usage/unplaced"), ("https://evil.example/", "/usage/"),
                             ("//evil.example/usage/", "/usage/"), ("/octavia/", "/usage/"), ("", "/usage/")]:
        r = client.post("/usage/refresh", data={"next": target})
        loc = urlsplit(r.headers["Location"])
        assert r.status_code == 303 and loc.path == "/usage/collecting", target
        assert parse_qs(loc.query)["next"] == [expected], target
        # The (instant) demo collection is done, so the collecting page forwards to the target.
        follow = client.get(r.headers["Location"])
        assert follow.status_code == 303 and follow.headers["Location"] == expected, target
    assert client.get("/usage/collecting?next=https://evil.example/").headers["Location"] == "/usage/"


def test_collection_failure_is_a_502():
    class Broken(MockBackend):
        def cached(self):
            raise PermissionError("Policy doesn't allow os_compute_api:servers:detail:get_all_tenants")

    r = create_app(backends={"usage": Broken()}, tools=["usage"]).test_client().get("/usage/")
    assert r.status_code == 502 and "get_all_tenants" in r.get_data(as_text=True)


# ---------------------------------------------------------------------------
# Background collection and the collecting page
# ---------------------------------------------------------------------------


def test_slow_collection_shows_collecting_page_then_data():
    backend = MockBackend(delay=0.3)
    c = create_app(backends={"usage": backend}, tools=["usage"]).test_client()
    r = c.get("/usage/aggregates/ssd-hosts")
    html = r.get_data(as_text=True)
    assert r.status_code == 202 and "Collecting usage data" in html
    status_url = re.search(r'data-status-url="([^"]+)"', html).group(1).replace("&amp;", "&")
    assert 'data-next="/usage/aggregates/ssd-hosts"' in html
    assert c.get(status_url).get_json() == {"state": "running"}
    time.sleep(0.35)
    assert c.get(status_url).get_json()["state"] == "ready"
    assert c.get("/usage/aggregates/ssd-hosts").status_code == 200


def test_refresh_waits_for_newer_data():
    backend = MockBackend(delay=0.3)
    c = create_app(backends={"usage": backend}, tools=["usage"]).test_client()
    backend.snapshot()  # data exists
    assert c.get("/usage/").status_code == 200
    r = c.post("/usage/refresh", data={"next": "/usage/"})
    waiting = c.get(r.headers["Location"])
    assert waiting.status_code == 202  # old data doesn't count as ready
    assert c.get("/usage/").status_code == 202  # nor does a page view during the delay
    time.sleep(0.35)
    assert c.get(r.headers["Location"]).headers["Location"] == "/usage/"


def test_background_collection_shared_between_workers(tmp_path):
    from usage_viz.backend import UsageBackend

    conn, calls = fake_conn()
    release = __import__("threading").Event()
    servers = conn.compute.servers

    def slow_servers(**q):
        release.wait(5)
        return servers(**q)

    conn.compute.servers = slow_servers
    a = UsageBackend(FakeClient(conn), cache_dir=str(tmp_path))
    b = UsageBackend(FakeClient(fake_conn()[0]), cache_dir=str(tmp_path))  # another worker
    assert a.cached() is None
    assert a.start()["state"] == "running"
    deadline = time.time() + 2
    while not b.running() and time.time() < deadline:  # b sees a's lock
        time.sleep(0.01)
    assert b.status()["state"] == "running" and b.start()["state"] == "running"
    release.set()
    a._thread.join(5)
    assert b.status()["state"] == "ready" and b.cached() is not None
    assert calls["servers"] == 1


def test_background_failure_is_reported_and_retried(tmp_path):
    from usage_viz.backend import UsageBackend

    conn, calls = fake_conn()

    def broken(**q):
        raise exceptions.ForbiddenException("Policy doesn't allow servers:detail:get_all_tenants")

    good = conn.compute.servers
    conn.compute.servers = broken
    client = FakeClient(conn)
    a = UsageBackend(client, cache_dir=str(tmp_path))
    asked = time.time()
    a.start(asked=asked)
    a._thread.join(5)
    state = UsageBackend(FakeClient(conn), cache_dir=str(tmp_path)).status(asked=asked)  # any worker
    assert state["state"] == "error" and "get_all_tenants" in state["error"]
    assert client.resets == 1
    # A new attempt (asked later) ignores the old error and succeeds.
    conn.compute.servers = good
    assert a.start(asked=time.time() + 0.001)["state"] == "running"
    a._thread.join(5)
    assert a.status()["state"] == "ready"
    assert not os.path.exists(a.cache_path("test-cloud", None)[:-5] + ".error.json")


def test_status_endpoint_restarts_idle_collection():
    backend = MockBackend(delay=0.2)
    c = create_app(backends={"usage": backend}, tools=["usage"]).test_client()
    # No page view started anything; polling the status starts the collection.
    assert c.get("/usage/collect-status?since=0&asked=0").get_json()["state"] == "running"
    assert c.get("/usage/collect-status?since=x").status_code == 400


# ---------------------------------------------------------------------------
# Hypervisor links and the floating panel
# ---------------------------------------------------------------------------


def test_flavor_tables_link_hypervisors_to_the_panel(client):
    html = client.get("/usage/flavors/m1").get_data(as_text=True)
    links = re.findall(r'<a class="hv-link" href="([^"]+)"\s+data-panel="([^"]+)" data-title="([^"]+)"', html)
    assert links and all(panel == page + "/panel" for page, panel, _ in links)
    assert ("/usage/hypervisors/compute-01-example-com", "/usage/hypervisors/compute-01-example-com/panel",
            "compute-01.example.com") in links
    assert 'id="usage-panel"' in html and 'class="usage-panel-close"' in html
    # Unplaced instances (the ERROR ones in the demo) have no hypervisor, so no link.
    error_rows = re.findall(r'<tr data-status="ERROR">(.*?)</tr>', html, re.S)
    assert error_rows and all('data-sort="">–</td>' in row and "hv-link" not in row for row in error_rows)


def test_hypervisor_panel_lists_instances_and_flavours(client):
    r = client.get("/usage/hypervisors/compute-02-example-com/panel")
    frag = r.get_data(as_text=True)
    assert r.status_code == 200 and "<html" not in frag and "suite-nav" not in frag
    flavours = frag.split("<h3>Flavours</h3>", 1)[1].split("<h3>Instances</h3>", 1)[0]
    assert re.findall(r'<td data-sort="([^"]+)">\1</td>', flavours) == ["m1.medium", "c2.xlarge"]
    # m1.medium: 2 vCPUs each, 6 instances, 12 vCPUs used (RAM/disk cells are formatted, so don't match)
    assert re.findall(r'<td class="num" data-sort="(\d+)">\1</td>', flavours)[:3] == ["2", "6", "12"]
    instances = frag.split("<h3>Instances</h3>", 1)[1]
    assert instances.count("<tr>") == 1 + 8  # header + 6 api + 2 db
    assert 'href="/usage/aggregates/ssd-hosts"' in frag


def test_hypervisor_panel_details(client):
    over = client.get("/usage/hypervisors/compute-01-example-com/panel").get_data(as_text=True)
    assert 'class="stat stat-bad"' in over and "20 / 16" in over and "Oversubscribed" in over
    two = client.get("/usage/hypervisors/gpu-02-example-com/panel").get_data(as_text=True)
    assert 'href="/usage/aggregates/gpu-a100"' in two and 'href="/usage/aggregates/maintenance"' in two
    empty = client.get("/usage/hypervisors/compute-03-example-com/panel").get_data(as_text=True)
    assert "No instances on this hypervisor." in empty
    assert client.get("/usage/hypervisors/nope/panel").status_code == 404


def test_hypervisor_page_is_the_no_js_fallback(client):
    r = client.get("/usage/hypervisors/compute-02-example-com")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "<h2>compute-02.example.com</h2>" in html and "<h3>Flavours</h3>" in html
    assert client.get("/usage/hypervisors/nope").status_code == 404


def test_hypervisor_panel_with_expired_data_starts_collection():
    backend = MockBackend(delay=0.3)
    c = create_app(backends={"usage": backend}, tools=["usage"]).test_client()
    r = c.get("/usage/hypervisors/compute-01-example-com/panel")
    assert r.status_code == 202 and "being collected again" in r.get_data(as_text=True)
    assert backend.running()


def test_hypervisor_slugs_are_unique():
    snap = build_snapshot()
    hv = snap.aggregates[0].hypervisors[0]
    hv.name = "COMPUTE-01.example.com"  # slugifies the same as compute-01.example.com
    slugs = {h.name: snap.hypervisor_slug(h.name) for h in snap.hypervisors}
    assert len(set(slugs.values())) == len(slugs)
    for name, slug in slugs.items():
        assert snap.hypervisor_by_slug(slug).name == name
    assert snap.hypervisor_slug(None) is None


def test_hypervisor_panel_has_cli_commands_and_copy_buttons(client):
    frag = client.get("/usage/hypervisors/compute-02-example-com/panel").get_data(as_text=True)
    assert "<code>openstack hypervisor show compute-02.example.com</code>" in frag
    assert re.search(r"<code>openstack server list --all-projects --host \S+ --long</code>", frag)
    assert frag.count('aria-label="Copy instance ID ') == 8 and 'aria-label="Copy project ID ' in frag
    page = client.get("/usage/hypervisors/compute-02-example-com").get_data(as_text=True)
    assert 'classList.add("js")' in page and "/static/copy.js?v=" in page
