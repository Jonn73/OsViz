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

"""The flavour tool: grouping by type and size, and eligibility by aggregate extra specs."""

import re
from types import SimpleNamespace as NS

import pytest

from flavor_viz import eligibility, viewmodel
from flavor_viz.backend import FlavorBackend
from flavor_viz.mock import MockBackend, inventory
from osviz import create_app

from .conftest import FakeClient


def _fid(n):
    return f"f1a0{n:04d}-0000-4000-8000-{n:012d}"


@pytest.fixture
def view():
    return viewmodel.build(inventory())


@pytest.fixture
def client():
    return create_app(backends={"flavors": MockBackend()}, tools=["flavors"]).test_client()


def _group(view, label):
    return next(g for g in view["groups"] if g["label"] == label)


# -- names and grouping ------------------------------------------------------------


def test_split_name():
    assert viewmodel.split_name("m1.large") == ("m1", "large")
    assert viewmodel.split_name("gpu.a100") == ("gpu", "a100")
    for odd in ("tiny", "g1.vgpu.large", ".large", "m1.", "m1 .large", "", None):
        assert viewmodel.split_name(odd) is None, odd


def test_groups_by_type_with_special_cases_last(view):
    assert [g["label"] for g in view["groups"]] == ["c2", "gpu", "hpc", "m1", "r5", "Special cases"]
    special = _group(view, "Special cases")
    assert special["special"] and special["dom_id"] == "special-cases"
    assert [f["name"] for f in special["flavors"]] == ["tiny", "g1.vgpu.large", "bm-gold"]
    assert view["flavors"] == 21 and view["types"] == 5 and view["hypervisors"] == 7


def test_sizes_sorted_and_bars_relative_to_the_group(view):
    m1 = _group(view, "m1")
    assert [f["size"] for f in m1["flavors"]] == ["tiny", "small", "legacy", "medium", "large", "xlarge"]
    xlarge, large = m1["flavors"][-1], m1["flavors"][-2]
    assert [b["pct"] for b in xlarge["bars"]] == [100, 100, 100]
    assert [b["pct"] for b in large["bars"]] == [50, 50, 50]
    assert [b["text"] for b in m1["flavors"][0]["bars"]] == ["1", "512 MiB", "1 GB"]
    assert m1["ranges"] == ["1–8 vCPUs", "512 MiB–16 GiB", "1 GB–160 GB"]
    assert _group(view, "c2")["ranges"][2] == "40 GB"  # one value, no range
    tiny = _group(view, "Special cases")["flavors"][0]
    assert tiny["bars"][2]["pct"] == 0 and tiny["bars"][0]["pct"] == 2  # tiny but visible; 0 disk empty


# -- Nova's AggregateInstanceExtraSpecsFilter ------------------------------------------


@pytest.mark.parametrize("value,req,ok", [
    ("true", "true", True), ("True", "true", False), ("a100", "<or> a100 <or> h100", True),
    ("v100", "<or> a100 <or> h100", False), ("4", "= 2", True), ("1", "= 2", False),
    ("2", "== 2.0", True), ("2", "!= 2", False), ("8", ">= 4", True), ("8", "<= 4", False),
    ("abc", "s== abc", True), ("abc", "s!= abc", False), ("b", "s> a", True), ("b", "s< a", False),
    ("avx2,sse4", "<in> avx2", True), ("avx2 sse4", "<all-in> avx2 sse4", True),
    ("avx2", "<all-in> avx2 sse4", False), ("x", "= 2", False), (None, "true", False), (None, None, True),
    ("x", "<or>", False),
])
def test_match(value, req, ok):
    assert eligibility.match(value, req) is ok


def test_requirements_are_scoped_or_unscoped_keys():
    specs = {"aggregate_instance_extra_specs:ssd": "true", "ssd2": "yes", "hw:cpu_policy": "dedicated",
             "resources:VGPU": "1", "aggregate_instance_extra_specs:": "x"}
    assert eligibility.requirements(specs) == {"ssd": "true", "ssd2": "yes"}


def test_host_metadata_is_the_union_of_its_aggregates():
    meta = eligibility.host_metadata([{"name": "a", "hosts": ["h1"], "metadata": {"gpu": "a100"}},
                                      {"name": "b", "hosts": ["h1", "h2"], "metadata": {"gpu": "h100"}}])
    assert meta["h1"] == {"gpu": {"a100": ["a"], "h100": ["b"]}}
    ok, checks = eligibility.check({"gpu": "h100"}, meta["h1"])
    assert ok and checks[0]["matched"] == "h100" and checks[0]["aggregates"] == ["b"]
    assert eligibility.check({"gpu": "h100"}, {}) == (False, [
        {"key": "gpu", "requirement": "h100", "ok": False, "matched": None, "values": [], "aggregates": []}])


def test_eligible_hypervisors(view):
    counts = {f["name"]: f["eligible"] for g in view["groups"] for f in g["flavors"]}
    assert counts["m1.large"] == 7 and counts["bm-gold"] == 7  # nothing the filter checks
    assert counts["r5.large"] == 3 and counts["c2.large"] == 2 and counts["gpu.any"] == 2
    assert counts["gpu.h100"] == 0

    d = viewmodel.detail(inventory(), _fid(20))
    assert [h["host"] for h in d["eligible"]] == ["compute-01", "compute-02", "compute-03"]
    assert d["eligible"][0]["checks"][0]["aggregates"] == ["ssd-hosts"]
    assert d["requirements"] == [("ssd", "true")]
    none = viewmodel.detail(inventory(), _fid(32))
    assert none["eligible"] == [] and len(none["blocked"]) == 7
    gpu01 = next(h for h in none["blocked"] if h["host"] == "gpu-01")
    assert gpu01["failed"][0]["values"] == ["a100"]
    assert viewmodel.detail(inventory(), "nope") is None


def test_unknown_eligibility_without_aggregates():
    inv = inventory() | {"aggregates": None, "hypervisors": None, "warnings": ["no aggregates"]}
    v = viewmodel.build(inv)
    assert v["hypervisors"] is None and all(f["eligible"] is None for g in v["groups"] for f in g["flavors"])
    assert viewmodel.detail(inv, _fid(20))["known"] is False


# -- pages -------------------------------------------------------------------------


def test_page_groups_and_popup_links(client):
    r = client.get("/flavors/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert re.findall(r'<details class="group(?: special)?(?: private)?" id="([^"]+)">', html) == [
        "type-c2", "type-gpu", "type-hpc", "type-m1", "type-r5", "special-cases"]
    links = re.findall(r'href="/flavors/flavor\?id=([^"]+)" data-panel="/flavors/flavor/panel\?id=\1"', html)
    assert len(links) == 21 and _fid(20) in links
    assert 'id="flavor-dialog"' in html and "/flavors/static/flavors.js?v=" in html
    assert '<span class="badge b-warn">private</span>' in html and '<span class="badge b-off">disabled</span>' in html
    assert 'style="width: 100%"' in html


def test_flavor_popup_and_page(client):
    client.get("/flavors/")
    r = client.get(f"/flavors/flavor/panel?id={_fid(30)}")
    frag = r.get_data(as_text=True)
    assert r.status_code == 200 and "<html" not in frag
    assert f"<code>openstack flavor show {_fid(30)}</code>" in frag
    assert "Eligible hypervisors (2 of 7)" in frag and "gpu-01.example.com" in frag
    assert "aggregate_instance_extra_specs:gpu" in frag and "resources:PGPU" in frag
    assert "Not eligible (5)" in frag and "not in its aggregates' metadata" in frag
    page = client.get(f"/flavors/flavor?id={_fid(32)}").get_data(as_text=True)
    assert "suite-nav" in page and "can't be scheduled" in page
    every = client.get(f"/flavors/flavor/panel?id={_fid(4)}").get_data(as_text=True)
    assert "allows every hypervisor" in every and "Not eligible" not in every
    assert client.get("/flavors/flavor/panel?id=nope").status_code == 404


def test_errors_reset_the_connection():
    class Broken(MockBackend):
        resets = 0

        def inventory(self, **_):
            raise RuntimeError("nova is down")

        def reset(self):
            Broken.resets += 1

    c = create_app(backends={"flavors": Broken()}, tools=["flavors"]).test_client()
    r = c.get("/flavors/")
    assert r.status_code == 502 and "nova is down" in r.get_data(as_text=True) and Broken.resets == 1
    assert c.get(f"/flavors/flavor/panel?id={_fid(1)}").status_code == 502
    assert c.get("/flavors/api/inventory").status_code == 502


# -- backend against a fake SDK connection -----------------------------------------------


def _conn(calls, aggregates_fail=False, access_fail=(), projects_fail=False, servers_fail=False):
    def flavors(**query):
        calls.append(query)
        return [{"id": "1", "name": "m1.tiny", "vcpus": 1, "ram": 512, "disk": 1, "extra_specs": {}},
                {"id": "2", "name": "p.one", "os-flavor-access:is_public": False},
                {"id": "3", "name": "p.two", "os-flavor-access:is_public": False}]

    def get_flavor_access(flavor_id):
        calls.append(("access", flavor_id))
        if flavor_id in access_fail:
            raise RuntimeError("403 forbidden")
        return [{"flavor_id": flavor_id, "tenant_id": "pa"}, {"flavor_id": flavor_id, "tenant_id": "pb"}]

    def projects():
        if projects_fail:
            raise RuntimeError("keystone says no")
        return [NS(id="pa", name="alpha"), NS(id="pz", name="other")]

    def servers(**query):
        calls.append(("servers", query))
        if servers_fail:
            raise RuntimeError("servers forbidden")
        # An SDK-like embedded flavour (2.47+: original_name, with the name copied into id), a plain
        # dict with only an ID (older clouds), and a server without a flavour.
        return [{"flavor": {"original_name": "m1.tiny", "id": "m1.tiny"}},
                {"flavor": {"original_name": "m1.tiny", "id": "m1.tiny"}}, {"flavor": {"id": "2"}}, {"flavor": None}]

    def aggregates():
        if aggregates_fail:
            raise RuntimeError("forbidden")
        return [{"id": 1, "name": "a", "hosts": ["h1"], "metadata": {}}]

    def hypervisors(**query):
        return [{"id": "x", "hypervisor_hostname": "h1.example.com", "service": {"host": "h1"}}]

    return NS(compute=NS(flavors=flavors, aggregates=aggregates, hypervisors=hypervisors,
                         get_flavor_access=get_flavor_access, servers=servers), identity=NS(projects=projects))


@pytest.mark.parametrize("supported", [True, False])
def test_backend_lists_every_flavour(monkeypatch, supported):
    pytest.importorskip("openstack")
    from openstack import utils

    monkeypatch.setattr(utils, "supports_microversion", lambda adapter, version: supported)
    calls = []
    inv = FlavorBackend(FakeClient(_conn(calls))).inventory()
    assert calls[0] == {"details": True, "is_public": "None", "get_extra_specs": not supported}
    assert sorted(c for c in calls[1:] if c[0] == "access") == [("access", "2"), ("access", "3")]  # only private
    assert ("servers", {"details": True, "all_projects": True}) in calls
    assert inv["instance_counts"] == {"by_id": {"2": 1}, "by_name": {"m1.tiny": 2}, "total": 4}
    assert inv["flavors"][0]["name"] == "m1.tiny" and inv["aggregates"][0]["name"] == "a"
    assert "access_project_ids" not in inv["flavors"][0] and inv["flavors"][1]["access_project_ids"] == ["pa", "pb"]
    assert inv["projects"] == {"pa": "alpha"}
    assert inv["hypervisors"][0]["service"]["host"] == "h1" and inv["warnings"] == []


def test_backend_without_aggregates(monkeypatch):
    pytest.importorskip("openstack")
    from openstack import utils

    monkeypatch.setattr(utils, "supports_microversion", lambda adapter, version: True)
    inv = FlavorBackend(FakeClient(_conn([], aggregates_fail=True))).inventory()
    assert inv["aggregates"] is None and inv["hypervisors"] is None and "forbidden" in inv["warnings"][0]
    assert len(inv["flavors"]) == 3


def test_backend_access_failures(monkeypatch):
    pytest.importorskip("openstack")
    from openstack import utils

    monkeypatch.setattr(utils, "supports_microversion", lambda adapter, version: True)
    inv = FlavorBackend(FakeClient(_conn([], access_fail={"3"}, projects_fail=True))).inventory()
    assert inv["flavors"][1]["access_project_ids"] == ["pa", "pb"] and inv["flavors"][2]["access_project_ids"] is None
    assert any("1 private flavour(s) (p.two): 403 forbidden" in w for w in inv["warnings"])
    assert any("Project names unavailable" in w for w in inv["warnings"]) and inv["projects"] == {}


# -- private flavours --------------------------------------------------------------


def test_private_flavours_and_their_projects(view):
    hpc = _group(view, "hpc")
    assert hpc["all_private"] and hpc["private"] == 2
    r5 = _group(view, "r5")
    assert r5["private"] == 1 and not r5["all_private"]
    by_name = {f["name"]: f for g in view["groups"] for f in g["flavors"]}
    assert by_name["m1.large"]["projects"] is None and by_name["m1.large"]["public"]
    assert [p["name"] for p in by_name["r5.2xlarge"]["projects"]] == ["batch", "web-team"]
    assert by_name["c2.8xlarge"]["projects"] == []
    assert [p["name"] for p in by_name["hpc.xlarge"]["projects"]] == ["batch", None]  # unknown names last
    unreadable = {"os-flavor-access:is_public": False, "access_project_ids": None}
    assert viewmodel.access(unreadable, {}) is None


def test_private_flavours_are_yellow_with_their_projects(client):
    html = client.get("/flavors/").get_data(as_text=True)
    assert '<details class="group private" id="type-hpc">' in html
    rows = re.findall(r'<a class="size( disabled)?( private)?"', html)
    assert sum(1 for _, private in rows if private) == 4
    assert ">2 projects: batch, web-team</span>" in html and ">no projects</span>" in html
    assert "1 private</span>" in html and "all private</span>" in html
    frag = client.get(f"/flavors/flavor/panel?id={_fid(22)}").get_data(as_text=True)
    assert "Project access (2)" in frag and 'data-copy="9c1f0e4b6a2d4f0e8b1a3c5d7e9f1a2b"' in frag
    nobody = client.get(f"/flavors/flavor/panel?id={_fid(13)}").get_data(as_text=True)
    assert "No project has access" in nobody and "openstack flavor set --project &lt;project&gt; c2.8xlarge" in nobody
    public = client.get(f"/flavors/flavor/panel?id={_fid(4)}").get_data(as_text=True)
    assert "Project access" not in public


# -- instance counts --------------------------------------------------------------


def test_backend_without_servers(monkeypatch):
    pytest.importorskip("openstack")
    from openstack import utils

    monkeypatch.setattr(utils, "supports_microversion", lambda adapter, version: True)
    inv = FlavorBackend(FakeClient(_conn([], servers_fail=True))).inventory()
    assert inv["instance_counts"] is None and any("servers forbidden" in w for w in inv["warnings"])
    assert viewmodel.build(inv)["groups"][0]["flavors"][0]["instances"] is None


def test_instance_counts(view):
    by_name = {f["name"]: f for g in view["groups"] for f in g["flavors"]}
    assert by_name["m1.medium"]["instances"] == 23 and by_name["gpu.h100"]["instances"] == 0
    assert by_name["m1.legacy"]["instances"] == 2  # counted by ID
    assert _group(view, "m1")["instances"] == 4 + 12 + 23 + 17 + 5 + 2
    assert view["unmatched"] == 3 and view["instances"] == sum(g["instances"] for g in view["groups"]) + 3
    counts = {"by_id": {"x": 1}, "by_name": {"a.b": 2}}
    assert viewmodel.instance_count({"id": "x", "name": "a.b"}, counts) == 3
    assert viewmodel.instance_count({"id": "x"}, None) is None


def test_instance_counts_on_the_page_and_popup(client):
    html = client.get("/flavors/").get_data(as_text=True)
    assert "<strong>3</strong> on unlisted flavours" in html and 'title="Instances using m1.medium"' in html
    assert "· 63 instances" in html
    d = client.get(f"/flavors/flavor/panel?id={_fid(3)}").get_data(as_text=True)
    assert "<th>instances</th><td>23</td>" in d and f"openstack server list --all-projects --flavor {_fid(3)}" in d
    inv = inventory() | {"instance_counts": None}
    assert viewmodel.build(inv)["instances"] is None and all(
        r["key"] != "instances" for r in viewmodel.detail(inv, _fid(3))["rows"])
