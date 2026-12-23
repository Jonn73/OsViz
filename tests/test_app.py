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

import socket

import pytest

from octavia_viz import viewmodel
from osviz import create_app
from octavia_viz.mock import MockBackend
from octavia_viz.resolve import InvalidQuery, ResolutionError, resolve


@pytest.fixture
def client():
    return create_app(backends={"octavia": MockBackend()}, tools=["octavia"]).test_client()


def test_resolve_ip():
    assert resolve(" 203.0.113.5 ") == ("ip", ["203.0.113.5"])
    assert resolve("2001:DB8::1") == ("ip", ["2001:db8::1"])


@pytest.mark.parametrize("bad", ["", "a b", "foo_bar.com", "-x.com", "x" * 254, "<script>"])
def test_resolve_rejects(bad):
    with pytest.raises(InvalidQuery):
        resolve(bad)


def test_resolve_dns(monkeypatch):
    def fake(host, *a, **kw):
        return [(socket.AF_INET, 0, 0, "", ("10.0.0.5", 0)),
                (socket.AF_INET, 0, 0, "", ("10.0.0.5", 0)),
                (socket.AF_INET6, 0, 0, "", ("fe80::1%eth0", 0, 0, 0))]
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert resolve("lb.example.com") == ("dns", ["10.0.0.5", "fe80::1"])


def test_resolve_dns_failure(monkeypatch):
    def fail(*a, **kw):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(ResolutionError):
        resolve("nope.invalid")


def test_viewmodel_edges():
    d = viewmodel.build(MockBackend().lookup(["192.0.2.1"])[0])
    kinds = sorted(e["kind"] for e in d["edges"])
    assert kinds.count("listener") == 2
    assert kinds.count("default") == 2      # both listeners share web-pool
    assert kinds.count("l7") == 1           # /api redirect to api-pool
    assert kinds.count("direct") == 1       # legacy-pool not on any listener
    assert kinds.count("monitor") == 2
    assert kinds.count("member") == 7
    ids = {n["dom_id"] for n in [d["lb"], *d["listeners"], *d["pools"]]}
    ids |= {m["dom_id"] for g in d["groups"] for m in g["members"]}
    ids |= {g["healthmonitor"]["dom_id"] for g in d["groups"] if g["healthmonitor"]}
    assert all(e["from"] in ids and e["to"] in ids for e in d["edges"])
    assert [p["title"] for p in d["pools"]] == ["web-pool", "api-pool", "legacy-pool"]


def test_status_class():
    assert viewmodel.status_class("ONLINE", "ACTIVE") == "ok"
    assert viewmodel.status_class("ONLINE", "PENDING_UPDATE") == "pending"
    assert viewmodel.status_class("ONLINE", "ERROR") == "bad"
    assert viewmodel.status_class("DEGRADED", "ACTIVE") == "warn"


def test_index_page(client):
    assert client.get("/octavia/").status_code == 200
    r = client.get("/octavia/?q=192.0.2.10")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "web-prod-lb" in html and "api-pool" in html and "/healthz" in html
    assert 'class="toggle"' in html


def test_invalid_query_is_escaped(client):
    r = client.get("/octavia/?q=<b>x</b>")
    assert r.status_code == 400
    assert "<b>x</b>" not in r.get_data(as_text=True)


def test_api(client):
    r = client.get("/octavia/api/lookup?q=192.0.2.10")
    assert r.status_code == 200
    assert r.get_json()["topologies"][0]["loadbalancer"]["vip_address"] == "192.0.2.10"


class _Empty(MockBackend):
    def lookup(self, addresses):
        return []


def test_not_found():
    r = create_app(backends={"octavia": _Empty()}, tools=["octavia"]).test_client().get("/octavia/?q=192.0.2.99")
    assert r.status_code == 404
    assert "No Octavia load balancer" in r.get_data(as_text=True)


def test_layout_is_top_down(client):
    import re

    html = client.get("/octavia/?q=192.0.2.10").get_data(as_text=True)
    tiers = [html.index(f'class="tier tier-{t}"') for t in ("lb", "listeners", "pools", "members")]
    assert tiers == sorted(tiers)
    assert 'class="col' not in html

    # All pools share one tier; no member or health monitor cards are in it.
    pools_tier = html[tiers[2]:tiers[3]]
    assert re.findall(r'class="node node-pool[^"]*" id="([^"]+)"', pools_tier) == [
        "pool-p0000001-0000-4000-8000-000000000001",
        "pool-p0000002-0000-4000-8000-000000000002",
        "pool-p0000003-0000-4000-8000-000000000003",
    ]
    assert 'class="node node-member' not in pools_tier and 'class="node node-hm' not in pools_tier

    # Each pool card has an expander pointing at its own children group in the members tier.
    expanders = re.findall(r'class="expander" data-children="([^"]+)"[^>]*>([^<]+)<', pools_tier)
    assert [label for _, label in expanders] == ["Members (3)", "Members (3)", "Members (1)"]
    members_tier = html[tiers[3]:]
    for target, _ in expanders:
        group = members_tier.split(f'id="{target}"', 1)[1].split('class="cluster pool-children"', 1)[0]
        pool_id = target.removesuffix("--children")
        assert f'data-pool="{pool_id}"' in members_tier
        assert "member-" in group
    assert html.count('class="mdot st-') == 7
    assert 'class="mdot st-bad" title="web-03: ERROR"' in html


def test_details_render_for_floating_panel(client):
    html = client.get("/octavia/?q=192.0.2.10").get_data(as_text=True)
    assert html.count('id="detail-panel"') == 1
    assert 'class="panel-tabs"' in html and 'class="panel-body"' in html
    # Every section link points at a hidden section that exists for the panel to copy.
    import re

    targets = re.findall(r'class="toggle" data-target="([^"]+)"', html)
    assert targets and len(targets) == len(set(targets))
    for t in targets:
        assert f'<div class="section" id="{t}" hidden>' in html
    assert "Show all members" in html and "Expand all" not in html


# -- copy buttons and CLI commands in the details panel ------------------------------


def test_sections_carry_openstack_cli_commands():
    d = viewmodel.build(MockBackend().lookup(["192.0.2.1"])[0])
    lb_id = d["id"]
    lb = {s["id"]: s for s in d["lb"]["sections"]}
    assert lb["details"]["cli"] == [f"openstack loadbalancer show {lb_id}"]
    assert lb["stats"]["cli"] == [f"openstack loadbalancer stats show {lb_id}"]
    assert lb["amphorae"]["cli"] == [f"openstack loadbalancer amphora list --loadbalancer {lb_id}"]
    listener = d["listeners"][0]
    lid = listener["dom_id"].removeprefix("listener-")
    assert listener["sections"][0]["cli"] == [f"openstack loadbalancer listener show {lid}"]
    group = d["groups"][0]
    pid = group["pool"]["dom_id"].removeprefix("pool-")
    assert group["pool"]["sections"][0]["cli"][0] == f"openstack loadbalancer pool show {pid}"
    member = group["members"][0]
    mid = member["dom_id"].removeprefix("member-")
    assert member["sections"][0]["cli"] == [f"openstack loadbalancer member show {pid} {mid}"]
    # Every section says how to get the same from the CLI, except an instance that wasn't found.
    for node in (d["lb"], *d["listeners"], *d["pools"], *(m for g in d["groups"] for m in g["members"])):
        for s in node["sections"]:
            if s["id"].startswith("instance") and not any(it["heading"] for it in s["items"]):
                assert s["cli"] == []
            else:
                assert s["cli"] and s["cli"][0].startswith("openstack ")


def test_identifier_rows_get_copy_buttons(client):
    d = viewmodel.build(MockBackend().lookup(["192.0.2.1"])[0])
    details = {r["key"]: r for r in d["lb"]["sections"][0]["items"][0]["rows"]}
    assert details["id"]["copy_text"] == d["id"]
    assert details["vip_port_id"]["copy_text"] and details["name"]["copy_text"] is None
    html = client.get("/octavia/?q=192.0.2.1").get_data(as_text=True)
    assert f'<button type="button" class="copy" data-copy="{d["id"]}"' in html
    assert f'data-copy="openstack loadbalancer show {d["id"]}"' in html
    assert "built-in method" not in html and "/static/copy.js?v=" in html
    # The buttons live in the hidden sections the panel copies, never on the card face.
    face = html.split('<nav class="node-links">', 1)[0]
    assert 'class="copy"' not in face.rsplit('<article', 1)[1]
