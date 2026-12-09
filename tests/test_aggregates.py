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

import re
from collections import Counter
from types import SimpleNamespace as NS

import pytest

from aggregate_viz import viewmodel
from aggregate_viz.mock import MockBackend
from osviz import create_app

from .conftest import FakeClient


@pytest.fixture
def view():
    return viewmodel.build(MockBackend().inventory())


@pytest.fixture
def client():
    return create_app(backends={"aggregates": MockBackend()}, tools=["aggregates"]).test_client()


def _group(view, name):
    return next(g for g in view["groups"] if g["name"] == name)


def test_groups_sorted_by_hypervisor_count_with_unassigned_last(view):
    # Most hypervisors first, ties by name; the default group is last whatever its size.
    assert [(g["name"], g["hypervisor_count"]) for g in view["groups"]] == [
        ("ssd-hosts", 3), ("gpu-a100", 2), ("maintenance", 2), ("new-rack-b", 0), ("unassigned", 2)]
    assert view["groups"][-1]["synthetic"] is True


def test_unassigned_last_even_when_largest():
    inv = MockBackend().inventory()
    for agg in inv["aggregates"]:
        agg["hosts"] = []
    assert [g["name"] for g in viewmodel.build(inv)["groups"]][-1] == "unassigned"


def test_unassigned_holds_hypervisors_in_no_aggregate(view):
    names = [r["host"] for r in _group(view, "unassigned")["hypervisors"]]
    assert names == ["compute-07", "compute-08"]
    assert view["totals"] == {"aggregates": 4, "hypervisors": 7, "unassigned": 2, "multi": 2,
                              "down": 1, "disabled": 1}


def test_host_in_two_aggregates(view):
    ssd = {r["host"]: r for r in _group(view, "ssd-hosts")["hypervisors"]}
    maint = {r["host"]: r for r in _group(view, "maintenance")["hypervisors"]}
    assert ssd["compute-03"]["other_aggregates"] == ["maintenance"]
    assert maint["compute-03"]["other_aggregates"] == ["ssd-hosts"]
    assert ssd["compute-03"]["dom_id"] != maint["compute-03"]["dom_id"]
    assert ssd["compute-03"]["status_class"] == "warn"
    assert ssd["compute-03"]["disabled_reason"].startswith("Memory DIMM")


def test_missing_host_and_empty_aggregate(view):
    gpu = _group(view, "gpu-a100")
    assert [m["host"] for m in gpu["missing_hosts"]] == ["gpu-99"]
    assert gpu["status_class"] == "bad"  # gpu-02 is down
    assert gpu["up"] == 1 and gpu["hypervisor_count"] == 2
    empty = _group(view, "new-rack-b")
    assert empty["hypervisors"] == [] and empty["host_count"] == 0 and empty["status_class"] == "info"


def test_usage_bars(view):
    ssd = _group(view, "ssd-hosts")
    assert ssd["vcpu"] == {"text": "78 / 192 (41%)", "pct": 41, "level": "ok"}
    c08 = _group(view, "unassigned")["hypervisors"][1]
    assert c08["host"] == "compute-08" and c08["ram"]["level"] == "bad" and c08["disk"]["level"] == "bad"
    c01 = ssd["hypervisors"][0]
    assert c01["host"] == "compute-01" and c01["ram"] == {"text": "470 / 512 GiB (92%)", "pct": 92,
                                                          "level": "warn"}
    assert viewmodel.usage(5, 0) == {"text": "n/a", "pct": 0, "level": "info"}
    assert viewmodel.usage(None, 10) is None
    assert viewmodel.usage(3584, 16384, " GiB", 1024)["text"] == "3.5 / 16.0 GiB (22%)"


def test_newer_nova_without_usage_figures():
    inv = MockBackend().inventory()
    for hv in inv["hypervisors"]:
        for key in ("vcpus", "vcpus_used", "memory_mb", "memory_mb_used", "local_gb", "local_gb_used",
                    "running_vms"):
            hv[key] = None
    view = viewmodel.build(inv)
    assert view["usage_known"] is False
    ssd = _group(view, "ssd-hosts")
    assert ssd["vcpu"] is None
    assert ssd["hypervisors"][0]["vms"] == 12  # counted from the server list instead


def test_page_renders(client):
    r = client.get("/aggregates/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert html.count('class="agg-card') == 5
    # 9 placements (3 ssd + 2 maintenance + 2 gpu + 2 unassigned) + 1 missing host
    assert html.count('class="hv-row st-') == 9 + 1
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert [i for i, n in Counter(ids).items() if n > 1] == []
    assert "no hypervisor record" in html and "gpu-99" in html
    assert "Memory DIMM replacement" in html


def test_api_and_error(client):
    assert client.get("/aggregates/api/inventory").get_json()["microversion"] == "2.87"

    class Broken(MockBackend):
        def inventory(self, **_):
            raise PermissionError("Policy doesn't allow os_compute_api:os-aggregates:index")

    r = create_app(backends={"aggregates": Broken()}, tools=["aggregates"]).test_client().get("/aggregates/")
    assert r.status_code == 502
    assert "os-aggregates:index" in r.get_data(as_text=True)


class _Res:
    def __init__(self, **kw):
        self.kw = kw

    def to_dict(self, **_):
        return self.kw


def _backend(monkeypatch, microversion, services_exc=None):
    pytest.importorskip("openstack")
    from aggregate_viz.backend import AggregateBackend

    calls = {}

    def hypervisors(**query):
        calls["hypervisors"] = query
        return [_Res(id="h1", hypervisor_hostname="c1", service={"host": "c1"})]

    def services(**query):
        calls["services"] = query
        if services_exc:
            raise services_exc
        return [_Res(host="c1", zone="nova")]

    b = AggregateBackend(FakeClient(NS(compute=NS(aggregates=lambda: [_Res(id=1, name="a", hosts=["c1"])],
                                                  hypervisors=hypervisors, services=services))))
    monkeypatch.setattr("osviz.shared.hypervisor_microversion", lambda conn: microversion)
    return b, calls


def test_backend_requests_usage_microversion(monkeypatch):
    b, calls = _backend(monkeypatch, "2.87")
    inv = b.inventory()
    assert calls["hypervisors"] == {"details": True, "microversion": "2.87", "with_servers": True}
    assert calls["services"] == {"binary": "nova-compute"}
    assert inv["aggregates"][0]["name"] == "a" and inv["warnings"] == []


def test_backend_old_nova_skips_with_servers(monkeypatch):
    b, calls = _backend(monkeypatch, "2.40")
    b.inventory()
    assert calls["hypervisors"] == {"details": True, "microversion": "2.40"}


def test_backend_services_failure_is_a_warning(monkeypatch):
    b, _ = _backend(monkeypatch, "2.87", services_exc=PermissionError("403"))
    inv = b.inventory()
    assert inv["services"] == [] and "Compute services unavailable" in inv["warnings"][0]


def test_hypervisors_in_several_aggregates(view):
    multi = {m["host"]: m for m in view["multi"]}
    assert sorted(multi) == ["compute-03", "gpu-02"]
    assert [a["name"] for a in multi["compute-03"]["aggregates"]] == ["maintenance", "ssd-hosts"]
    assert multi["gpu-02"]["status_class"] == "bad"
    # Each link points at a real card and at that hypervisor's row inside it.
    groups = {g["dom_id"]: g for g in view["groups"]}
    for m in view["multi"]:
        for a in m["aggregates"]:
            assert a["row_id"] in {r["dom_id"] for r in groups[a["dom_id"]]["hypervisors"]}


def test_no_overlap_gives_empty_list():
    inv = MockBackend().inventory()
    for agg in inv["aggregates"]:
        if agg["name"] == "maintenance":
            agg["hosts"] = []
    view = viewmodel.build(inv)
    assert view["multi"] == [] and view["totals"]["multi"] == 0


def test_page_lists_multi_aggregate_hypervisors(client):
    html = client.get("/aggregates/").get_data(as_text=True)
    section = html.split('<section class="multi" id="multi"', 1)[1].split("</section>", 1)[0]
    assert section.count('class="multi-row') == 2
    links = re.findall(r'class="agg-link" href="#([^"]+)" data-agg="([^"]+)" data-row="([^"]+)"', section)
    assert len(links) == 4
    for href, agg, row in links:
        assert href == row and row.startswith(agg + "--hv-")
        assert f'id="{agg}"' in html and f'data-details="{row}"' in html
    # Cards appear in hypervisor-count order.
    cards = re.findall(r'class="agg-card[^"]*" id="([^"]+)"', html)
    assert cards[0] == "agg-1" and cards[-1] == "agg-unassigned"
    assert re.search(r'class="agg-card st-\w+ synthetic" id="agg-unassigned"', html)
    assert html.count(" synthetic\"") == 1  # only the default card is styled as special


def test_detail_panes_have_cli_commands_and_copy_buttons(view, client):
    real = next(g for g in view["groups"] if not g["synthetic"])
    assert real["cli"] == [f"openstack aggregate show {real['id']}"]
    assert next(g for g in view["groups"] if g["synthetic"])["cli"] == []
    hv = real["hypervisors"][0]
    assert hv["cli"][0].startswith("openstack hypervisor show ")
    assert f"openstack compute service list --host {hv['host']} --service nova-compute" in hv["cli"]
    assert any(r["copy_text"] for r in hv["details"] if r["key"] == "id")
    html = client.get("/aggregates/").get_data(as_text=True)
    assert f"<code>openstack aggregate show {real['id']}</code>" in html
    assert 'title="Copy the command"' in html and "/static/copy.js?v=" in html
    assert "built-in method" not in html
    # Not on the clickable cards or table rows, which would toggle them.
    for block in re.findall(r'<article class="agg-card.*?</article>', html, re.S):
        assert 'class="copy"' not in block
    for row in re.findall(r'<tr class="hv-row.*?</tr>', html, re.S):
        assert 'class="copy"' not in row


def test_multi_link_is_a_button_and_the_map_has_its_data(client):
    import json

    html = client.get("/aggregates/").get_data(as_text=True)
    assert 'class="button ghost multi-button" href="#multi"' in html
    assert "data-open-map" in html and 'id="agg-map"' in html and "aggregates-map.js" in html
    assert 'href="/aggregates/?refresh=1"' in html
    data = json.loads(re.search(r'<script type="application/json" id="agg-map-data">(.*?)</script>', html, re.S)
                      .group(1))
    assert all(a["count"] for a in data["aggregates"])            # empty aggregates aren't drawn
    by_name = {h["name"]: h for h in data["hypervisors"]}
    assert len(by_name) == len(MockBackend().inventory()["hypervisors"])
    gpu = by_name["gpu-02.example.com"]
    assert len(gpu["groups"]) == 2 and set(gpu["rows"]) == set(gpu["groups"])
    for group, row in gpu["rows"].items():                          # rows the page can open
        assert f'id="{row}"' in html and row.startswith(group + "--hv-")


def test_map_layout_puts_each_dot_in_exactly_its_circles():
    """Runs aggregates-map.js's layout (needs the optional mini-racer V8 binding)."""
    import json
    import pathlib

    py_mini_racer = pytest.importorskip("py_mini_racer")
    data = viewmodel.build(MockBackend().inventory())["map"]
    ctx = py_mini_racer.MiniRacer()
    ctx.eval("var window = {}; var document = {getElementById: function () { return null; }, "
             "querySelector: function () { return null; }};")
    ctx.eval((pathlib.Path(__file__).parent.parent / "aggregate_viz/static/aggregates-map.js").read_text())
    out = json.loads(ctx.eval(
        "JSON.stringify((function () { var l = window.osvizAggregateLayout(%s); return {r: l.r, "
        "groups: l.groups.map(function (g) { return {id: g.id, cx: g.cx, cy: g.cy, r: g.r}; }), "
        "nodes: l.nodes.map(function (m) { return {x: m.x, y: m.y, groups: m.h.groups}; }), "
        "shared: l.groups.filter(function (g) { return g.shared; }).map(function (g) { return g.id; })}; })())"
        % json.dumps(data)))
    for n in out["nodes"]:
        for g in out["groups"]:
            d = ((n["x"] - g["cx"]) ** 2 + (n["y"] - g["cy"]) ** 2) ** 0.5
            if g["id"] in n["groups"]:
                assert d + out["r"] <= g["r"]
            else:
                assert d - out["r"] >= g["r"]
    # Dotted outlines: only aggregates sharing a hypervisor with another.
    names = {a["id"]: a["name"] for a in data["aggregates"]}
    multi = {a["name"] for m in viewmodel.build(MockBackend().inventory())["multi"] for a in m["aggregates"]}
    assert {names[i] for i in out["shared"]} == multi and multi


def test_show_only_down_or_disabled_hypervisors(client):
    inv = MockBackend().inventory()
    down = viewmodel.build(inv, show="down")
    names = {r["name"] for g in down["groups"] for r in g["hypervisors"]}
    assert names == {"gpu-02.example.com"} and down["shown"] == 1 and down["show_label"] == "down"
    assert {g["name"] for g in down["groups"]} == {"gpu-a100", "maintenance"}   # only groups with a match
    assert all(g["shown"] == 1 for g in down["groups"]) and down["totals"] == viewmodel.build(inv)["totals"]
    assert [h["name"] for h in down["map"]["hypervisors"]] == ["gpu-02.example.com"]
    assert [m["name"] for m in down["multi"]] == ["gpu-02.example.com"]
    disabled = viewmodel.build(inv, show="disabled")
    assert disabled["shown"] == 1 and all(r["status"] == "disabled" for g in disabled["groups"]
                                          for r in g["hypervisors"])
    assert viewmodel.build(inv, show="bogus")["show"] is None

    html = client.get("/aggregates/").get_data(as_text=True)
    assert 'href="/aggregates/?show=down"' in html and 'href="/aggregates/?show=disabled"' in html
    html = client.get("/aggregates/?show=down").get_data(as_text=True)
    assert "Showing only the <strong>1 down</strong> hypervisor," in html and "Show all hypervisors" in html
    assert 'aria-current="page"' in html and "Down hypervisors (1 of" in html
    assert 'href="/aggregates/?refresh=1&amp;show=down"' in html
    assert client.get("/aggregates/?show=down&refresh=1").headers["Location"] == "/aggregates/?show=down"
