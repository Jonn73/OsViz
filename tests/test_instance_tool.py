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

"""The instance network tool: backend (against a fake SDK connection), view model and pages."""

import json
import re
from types import SimpleNamespace as NS

import pytest

from instance_viz import mock, viewmodel
from instance_viz.mock import MockBackend
from osviz import create_app

from .conftest import FakeClient


class Res:
    """A fake SDK resource: attributes plus to_dict() with API names."""

    def __init__(self, **data):
        self._data = data
        self.__dict__.update({k.replace(":", "_").replace("-", "_"): v for k, v in data.items()})

    def to_dict(self, computed=False, original_names=True):
        return dict(self._data)


class NotFoundException(Exception):
    pass


class ForbiddenException(Exception):
    status_code = 403


def _view(server_id=None, horizon=None):
    return viewmodel.build(mock.topology(server_id or mock._WEB01), horizon)


def _nodes(view):
    yield view["instance"]
    yield view["hypervisor"]
    yield from view["routers"]
    yield from view["ports"]
    yield from view["security_groups"]
    yield from view["volumes"]
    for n in view["networks"]:
        yield n["network"]
        yield from n["subnets"]


def _pop(view, pop_id):
    return next(p for p in view["pops"] if p["id"] == pop_id)


def _chips(node):
    return [c["text"] for c in node["chips"]]


# -- view model -----------------------------------------------------------------


def test_diagram_tiers_and_edges():
    view = _view()
    assert [r["title"] for r in view["routers"]] == ["web-router"]
    assert [(n["network"]["title"], [s["title"] for s in n["subnets"]]) for n in view["networks"]] == [
        ("app-net", ["10.10.0.0/24", "fd00:10::/64"]), ("db-net", ["172.16.20.0/24"])]
    assert [p["title"] for p in view["ports"]] == ["10.10.0.21 +1", "172.16.20.21"]
    kinds = sorted(e["kind"] for e in view["edges"])
    assert kinds == ["host", "iface", "iface", "port", "port", "port", "router", "router",
                     "sg", "sg", "volume", "volume"]
    ids = {n["dom_id"] for n in _nodes(view)}
    assert all(e["from"] in ids and e["to"] in ids for e in view["edges"])
    # Every popup a card or chip names exists, and ids are unique.
    pops = {p["id"] for p in view["pops"]}
    refs = [n["pop_id"] for n in _nodes(view)] + [c["pop_id"] for n in _nodes(view) for c in n["chips"] if c["pop_id"]]
    assert set(refs) <= pops and len(ids) == len(list(_nodes(view)))


def test_unused_subnet_is_only_in_the_network_popup():
    view = _view()
    app = view["networks"][0]
    sections = _pop(view, app["network"]["pop_id"])["sections"]
    other = next(s for s in sections if s["title"].startswith("Other subnets"))
    assert other["table"]["rows"] == [["10.10.9.0/24", "app-spare", "10.10.9.1"]]
    agents = next(s for s in sections if s["title"] == "DHCP agents")
    assert [r[0] for r in agents["table"]["rows"]] == ["network-01", "network-02"]


def test_dhcp_hosts_per_subnet():
    view = _view()
    v4, v6 = view["networks"][0]["subnets"]
    assert _chips(v4) == ["DHCP network-01", "DHCP network-02"]
    # No DHCP port on the IPv6 subnet: the network's agents serve it.
    assert _chips(v6) == ["DHCP network-01", "DHCP network-02"]
    db = view["networks"][1]["subnets"][0]
    assert _chips(db) == ["DHCP off"]
    assert not any(c.startswith("DHCP") for c in _chips(view["networks"][0]["network"]))


def test_dhcp_without_agents_or_ports():
    topo = mock.topology(mock._WEB01)
    for n in topo["networks"]:
        n["dhcp_ports"], n["dhcp_agents"] = [], None
    view = viewmodel.build(topo)
    assert _chips(view["networks"][0]["subnets"][0]) == ["DHCP: no agent"]


def test_router_l3_hosts_and_ha_state():
    router = _view()["routers"][0]
    assert [(c["text"], c["status"]) for c in router["chips"]] == [
        ("network-01 · active", "ok"), ("network-02 · standby", "info"), ("network-03 · standby", "bad")]
    assert [b["text"] for b in router["badges"]] == ["ACTIVE", "HA"]
    assert router["sub"] == "gw public 203.0.113.2"


def test_router_ovn_gateway_chassis_and_unknown_host():
    topo = mock.topology(mock._WEB01)
    topo["routers"][0]["l3_agents"] = None
    topo["routers"][0]["gateway_ports"] = [{"id": "gp", "status": "ACTIVE", "binding:host_id": "gw-node-2",
                                            "fixed_ips": [{"ip_address": "203.0.113.2"}]}]
    assert _chips(viewmodel.build(topo)["routers"][0]) == ["gw-node-2 · gateway"]
    topo["routers"][0]["gateway_ports"] = []
    assert _chips(viewmodel.build(topo)["routers"][0]) == ["host unknown"]


def test_many_hosts_fold_into_more_chip():
    topo = mock.topology(mock._WEB01)
    topo["routers"][0]["l3_agents"] = [mock._agent(f"a{i}", "L3 agent", f"compute-{i:02d}", mode="dvr")
                                       for i in range(9)]
    chips = _chips(viewmodel.build(topo)["routers"][0])
    assert chips[0] == "compute-00 · dvr" and len(chips) == viewmodel.MAX_HOST_CHIPS + 1
    assert chips[-1] == "+3 more"


def test_ports_security_groups_and_volumes():
    view = _view()
    assert _chips(view["ports"][0]) == ["FIP 203.0.113.40"]
    web = next(g for g in view["security_groups"] if g["title"] == "web")
    rules = next(s for s in _pop(view, web["pop_id"])["sections"] if s["title"] == "Rules")
    assert ["ingress", "IPv4", "icmp", "any", "0.0.0.0/0", ""] in rules["table"]["rows"]
    assert ["ingress", "IPv4", "tcp", "22", "192.0.2.0/24", "SSH from bastion"] in rules["table"]["rows"]
    default = next(g for g in view["security_groups"] if g["title"] == "default")
    rules = next(s for s in _pop(view, default["pop_id"])["sections"] if s["title"] == "Rules")
    assert ["ingress", "IPv4", "any", "any", "group default", ""] in rules["table"]["rows"]
    root, data = view["volumes"]
    assert root["sub"] == "40 GiB · ssd · /dev/vda" and _chips(root) == ["boot volume"]
    assert _chips(data) == ["encrypted"]


def test_hypervisor_card():
    hv = _view()["hypervisor"]
    assert hv["title"] == "compute-03.cloud.example.com" and hv["status"] == "ok"
    assert _chips(hv) == ["AZ nova", "aggregate ssd-hosts"]
    topo = mock.topology(mock._APP_A)
    del topo["server"]["OS-EXT-SRV-ATTR:hypervisor_hostname"]
    topo["hypervisor"] = None
    hv = viewmodel.build(topo)["hypervisor"]
    assert hv["title"] == "Not visible" and hv["dom_id"] == "hypervisor-unknown"


def test_horizon_links_go_in_popups():
    view = _view(horizon="https://horizon.example.com/dashboard/")
    links = _pop(view, view["instance"]["pop_id"])["links"]
    assert links == [{"label": "Open in Horizon", "href":
                      f"https://horizon.example.com/dashboard/project/instances/{mock._WEB01}/"}]
    assert _pop(_view(), _view()["instance"]["pop_id"])["links"] == []


def test_popups_carry_openstack_cli_commands():
    view = _view()
    inst = _pop(view, view["instance"]["pop_id"])
    assert inst["cli"] == [f"openstack server show {mock._WEB01}"]
    port = view["ports"][0]
    assert _pop(view, port["pop_id"])["cli"] == [f"openstack port show {port['dom_id'].removeprefix('port-')}"]
    net = view["networks"][0]["network"]
    nid = net["dom_id"].removeprefix("network-")
    assert _pop(view, net["pop_id"])["cli"] == [
        f"openstack network show {nid}", f"openstack network agent list --network {nid}",
        f"openstack subnet list --network {nid}"]
    subnet = view["networks"][0]["subnets"][0]
    assert _pop(view, subnet["pop_id"])["cli"] == [f"openstack subnet show {subnet['dom_id'].removeprefix('subnet-')}"]
    router = view["routers"][0]
    rid = router["dom_id"].removeprefix("router-")
    assert _pop(view, router["pop_id"])["cli"][0] == f"openstack router show {rid}"
    for node in (view["hypervisor"], *view["security_groups"], *view["volumes"]):
        assert _pop(view, node["pop_id"])["cli"][0].startswith("openstack ")
    # Text-only popups have no command; arguments are shell-quoted.
    assert viewmodel.cli("flavor", "show", "m1 small") == "openstack flavor show 'm1 small'"
    assert viewmodel.cli("port", "show", None) is None


def test_id_rows_get_copy_values():
    view = _view()
    inst = _pop(view, view["instance"]["pop_id"])
    rows = {r["key"]: r for r in inst["sections"][0]["rows"]}
    assert rows["id"]["copy_text"] == mock._WEB01
    assert rows["project"]["copy_text"] and " " not in rows["project"]["copy_text"]  # the ID, not "name (id)"
    assert rows["status"]["copy_text"] is None
    port = _pop(view, view["ports"][0]["pop_id"])
    prow = {r["key"]: r for r in port["sections"][0]["rows"]}
    assert prow["network"]["copy_text"] and prow["network"]["copy_text"] in prow["network"]["value"]
    raw = next(s for s in port["sections"] if s.get("raw"))["raw"]
    assert all(r["copy_text"] for r in raw if r["key"] in ("id", "network_id"))
    assert not any(r["copy_text"] for r in raw if r["key"] in ("mac_address", "status"))


def test_no_ports_or_networks():
    topo = mock.topology(mock._APP_A)
    topo.update(ports=[], networks=[], routers=[], security_groups=[])
    view = viewmodel.build(topo)
    assert [e["kind"] for e in view["edges"]] == ["host"]
    assert view["nova_only_groups"] == ["default", "web"]


# -- pages ------------------------------------------------------------------------


@pytest.fixture
def client():
    return create_app(backends={"instance": MockBackend()}, tools=["instance"]).test_client()


def test_unique_name_draws_the_diagram(client):
    r = client.get("/instance/?q=web-01")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert html.count('class="node ') == 14
    pops = set(re.findall(r'data-pop="(pop-\d+)"', html))
    assert pops == set(re.findall(r'<template id="(pop-\d+)"', html))
    edges = json.loads(re.search(r'class="edge-data">(.*?)</script>', html, re.S).group(1))
    assert len(edges) == 12
    assert "OS-EXT-SRV-ATTR:user_data" not in html


def test_cards_and_chips_open_the_side_panel(client):
    html = client.get("/instance/?q=web-01").get_data(as_text=True)
    assert 'id="info-panel"' in html and 'id="pop"' not in html
    targets = re.findall(r'data-pop="pop-\d+"([^>]*)>', html)
    assert targets and all('aria-controls="info-panel"' in attrs for attrs in targets)
    assert 'id="info-panel"' not in client.get("/instance/").get_data(as_text=True)


def test_copy_buttons_and_cli_in_the_panel(client):
    html = client.get("/instance/?q=web-01").get_data(as_text=True)
    assert f'<button type="button" class="copy" data-copy="{mock._WEB01}"' in html  # header and panel
    assert f'data-copy="openstack server show {mock._WEB01}"' in html
    assert f"<code>openstack server show {mock._WEB01}</code>" in html
    assert 'title="Copy the command"' in html
    assert "built-in method" not in html  # row keys must not shadow dict methods in Jinja
    assert f'data-copy="{mock._WEB01}" title="Copy the ID"' in html  # the panel's id row
    assert 'data-copy="ACTIVE"' not in html
    # Buttons sit in the popups and header, never inside a clickable card.
    cards = re.findall(r'<div class="node .*?\n</div>', html, re.S)
    assert cards and not any("class=\"copy\"" in c for c in cards)
    assert re.search(r'<script src="/static/copy\.js\?v=\d+"></script>', html)
    candidates = client.get("/instance/?q=app").get_data(as_text=True)
    assert f'data-copy="{mock._APP_A}"' in candidates and f'data-copy="{mock._APP_B}"' in candidates


def test_shared_name_lists_candidates(client):
    r = client.get("/instance/?q=app")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "2 instances are called" in html
    assert 'class="node ' not in html
    # Sorted by project name; each links to the instance by ID.
    assert html.index("batch") < html.index("web-team")
    for sid in (mock._APP_A, mock._APP_B):
        assert f'href="/instance/?q={sid}"' in html
    r = client.get(f"/instance/?q={mock._APP_B}")
    assert r.status_code == 200 and "SHUTOFF" in r.get_data(as_text=True)


def test_errors(client):
    assert client.get("/instance/?q=missing").status_code == 404
    assert client.get("/instance/", query_string={"q": "x" * 300}).status_code == 400
    assert client.get("/instance/api/lookup").status_code == 400
    page = client.get("/instance/")
    assert page.status_code == 200 and "Enter an instance" in page.get_data(as_text=True)


def test_api_lookup(client):
    r = client.get("/instance/api/lookup?q=app")
    assert r.status_code == 200 and r.json["topology"] is None
    assert [c["project_name"] for c in r.json["candidates"]] == ["batch", "web-team"]
    r = client.get("/instance/api/lookup?q=web-01")
    assert r.json["topology"]["server"]["name"] == "web-01"


def test_openstack_failure_resets_connection():
    class Broken(MockBackend):
        resets = 0

        def search(self, query):
            raise RuntimeError("boom")

        def reset(self):
            self.resets += 1

    backend = Broken()
    c = create_app(backends={"instance": backend}, tools=["instance"]).test_client()
    r = c.get("/instance/?q=web-01")
    assert r.status_code == 502 and "boom" in r.get_data(as_text=True) and backend.resets == 1


def test_portal_lists_tool():
    html = create_app(mock=True).test_client().get("/").get_data(as_text=True)
    assert "Instance Network Visualisation" in html and 'href="/instance/"' in html


# -- backend against a fake SDK connection -------------------------------------


SID = "11111111-2222-4333-8444-555555555555"


def _server(sid=SID, name="web", project="p1", **extra):
    data = {"id": sid, "name": name, "status": "ACTIVE", "tenant_id": project, "created": "t",
            "addresses": {"net": [{"addr": "10.0.0.5"}]}, "OS-EXT-SRV-ATTR:user_data": "c2VjcmV0",
            "OS-EXT-SRV-ATTR:hypervisor_hostname": "cmp-1.example.com", "OS-EXT-SRV-ATTR:host": "cmp-1",
            "image": {"id": "img1"}, "os-extended-volumes:volumes_attached": [{"id": "v1"}, {"id": "v2"}]}
    data.update(extra)
    return Res(**data)


def _fake_conn(servers=(), forbid_all_projects=False, calls=None):
    calls = calls if calls is not None else []
    servers = list(servers)

    def get_server(sid):
        calls.append(("get_server", sid))
        for s in servers:
            if s.id == sid:
                return s
        raise NotFoundException(sid)

    def list_servers(all_projects=False, **query):
        calls.append(("servers", all_projects, query.get("name")))
        if all_projects and forbid_all_projects:
            raise ForbiddenException("Policy doesn't allow")
        return [s for s in servers if re.fullmatch(query["name"][1:-1], s.name or "")]

    ports = {
        ("device_id", SID): [Res(id="port1", network_id="n1", status="ACTIVE", device_id=SID,
                                 fixed_ips=[{"subnet_id": "s1", "ip_address": "10.0.0.5"}], security_groups=["sg1"])],
        ("network:dhcp", "n1"): [Res(id="dhcp1", **{"binding:host_id": "net-1"}, status="ACTIVE",
                                     fixed_ips=[{"subnet_id": "s1", "ip_address": "10.0.0.2"}])],
        ("network:router_interface", "n1"): [Res(id="rp1", device_id="r1",
                                                 fixed_ips=[{"subnet_id": "s1", "ip_address": "10.0.0.1"}])],
        ("network:router_gateway", "r1"): [Res(id="gw1", **{"binding:host_id": "gw-chassis"})],
    }

    def list_ports(**q):
        calls.append(("ports", tuple(sorted(q.items()))))
        if "device_owner" in q:
            return ports.get((q["device_owner"], q.get("network_id") or q.get("device_id")), [])
        return ports.get(("device_id", q.get("device_id")), [])

    def l3_agents(router_id):
        raise ForbiddenException("admin only")

    def get_volume(vid):
        if vid == "v2":
            raise ForbiddenException("not yours")
        return Res(id=vid, name="data", size=10, status="in-use", attachments=[{"server_id": SID, "device": "/dev/vdb"}])

    def get_project(pid):
        calls.append(("get_project", pid))
        if pid == "p2":
            raise ForbiddenException("no")
        return Res(id=pid, name=f"proj-{pid}")

    compute = NS(
        get_server=get_server, servers=list_servers,
        hypervisors=lambda **q: calls.append(("hypervisors", tuple(sorted(q.items())))) or [
            Res(id="h1", hypervisor_hostname="cmp-1.example.com", state="up", status="enabled"),
            Res(id="h2", hypervisor_hostname="cmp-1.example.com.old", state="down", status="enabled")],
        aggregates=lambda: [Res(name="ssd", hosts=["cmp-1"]), Res(name="gpu", hosts=["cmp-2"]),
                            Res(name="all", hosts=["cmp-1", "cmp-2"])],
    )
    network = NS(
        ports=list_ports,
        ips=lambda port_id: [Res(id="fip1", floating_ip_address="203.0.113.5", port_id=port_id)],
        get_network=lambda nid: Res(id=nid, name={"n1": "app-net", "ext": "public"}[nid]),
        subnets=lambda network_id: [Res(id="s1", cidr="10.0.0.0/24", network_id=network_id, enable_dhcp=True)],
        network_hosting_dhcp_agents=lambda nid: [Res(id="a1", host="net-1", alive=True)],
        get_router=lambda rid: Res(id=rid, name="rtr", status="ACTIVE",
                                   external_gateway_info={"network_id": "ext"}),
        routers_hosting_l3_agents=l3_agents,
        get_security_group=lambda sid: Res(id=sid, name={"sg1": "web", "sg2": "default"}[sid],
                                           security_group_rules=[{"direction": "ingress", "remote_group_id": "sg2"}]),
    )
    return NS(compute=compute, network=network,
              block_storage=NS(get_volume=get_volume),
              identity=NS(get_project=get_project),
              image=NS(get_image=lambda iid: Res(id=iid, name="ubuntu"))), calls


@pytest.fixture
def backend_for(monkeypatch):
    pytest.importorskip("openstack")
    from openstack import utils

    from instance_viz.backend import InstanceBackend

    monkeypatch.setattr(utils, "maximum_supported_microversion", lambda proxy, version: "2.87")

    def make(**kw):
        conn, calls = _fake_conn(**kw)
        return InstanceBackend(FakeClient(conn)), calls

    return make


def test_search_by_id_and_name(backend_for):
    backend, calls = backend_for(servers=[_server(), _server("22222222-0000-4000-8000-000000000000", "web", "p2"),
                                          _server("33333333-0000-4000-8000-000000000000", "Other")])
    found = backend.search(SID)
    assert [c["id"] for c in found] == [SID] and found[0]["project_name"] == "proj-p1"
    assert found[0]["addresses"] == ["10.0.0.5"] and "OS-EXT-SRV-ATTR:user_data" not in found[0]

    found = backend.search("web")
    assert sorted((c["project_id"], c["project_name"]) for c in found) == [("p1", "proj-p1"), ("p2", None)]
    assert ("servers", True, "^[wW][eE][bB]$") in calls

    # Names are matched ignoring case, exact matches first.
    assert [c["name"] for c in backend.search("other")] == ["Other"]
    assert [c["name"] for c in backend.search("WEB")] == ["web", "web"]
    # A UUID that is no instance's ID is tried as a name.
    assert backend.search("44444444-0000-4000-8000-000000000000") == []


def test_search_falls_back_to_own_project(backend_for):
    backend, calls = backend_for(servers=[_server()], forbid_all_projects=True)
    assert [c["id"] for c in backend.search("web")] == [SID]
    assert [c for c in calls if c[0] == "servers"] == [("servers", True, "^[wW][eE][bB]$"),
                                                         ("servers", False, "^[wW][eE][bB]$")]


def test_search_escapes_regex(backend_for):
    backend, calls = backend_for(servers=[_server(name="a.b"), _server("22222222-0000-4000-8000-000000000000", "axb")])
    assert [c["name"] for c in backend.search("a.b")] == ["a.b"]


def test_search_exact_case_first(backend_for):
    backend, _ = backend_for(servers=[_server(name="Web"), _server("22222222-0000-4000-8000-000000000000", "web")])
    assert [c["name"] for c in backend.search("web")] == ["web", "Web"]


def test_topology(backend_for):
    backend, calls = backend_for(servers=[_server()])
    t = backend.topology(SID)
    assert "OS-EXT-SRV-ATTR:user_data" not in t["server"]
    assert t["project"] == {"id": "p1", "name": "proj-p1"}
    assert t["image"] == {"id": "img1", "name": "ubuntu"}
    assert t["hypervisor"]["id"] == "h1" and t["aggregates"] == ["all", "ssd"]
    assert ("hypervisors", (("details", True), ("hypervisor_hostname_pattern", "cmp-1.example.com"),
                            ("microversion", "2.87"))) in calls
    [port] = t["ports"]
    assert port["floating_ips"][0]["floating_ip_address"] == "203.0.113.5"
    [net] = t["networks"]
    assert net["name"] == "app-net" and [s["id"] for s in net["subnets"]] == ["s1"]
    assert [p["id"] for p in net["dhcp_ports"]] == ["dhcp1"] and net["dhcp_agents"][0]["host"] == "net-1"
    [router] = t["routers"]
    assert router["name"] == "rtr" and router["l3_agents"] is None
    assert router["interfaces"] == [{"port_id": "rp1", "network_id": "n1", "owner": "network:router_interface",
                                     "subnet_id": "s1", "ip_address": "10.0.0.1"}]
    assert router["gateway_ports"][0]["binding:host_id"] == "gw-chassis"
    assert [g["name"] for g in t["security_groups"]] == ["web"]
    assert t["security_group_names"] == {"sg1": "web", "sg2": "default"}
    assert t["networks_by_id"] == {"n1": "app-net", "ext": "public"}
    assert t["volumes"][0]["name"] == "data" and t["volumes"][1] == {"id": "v2", "error": True}
    assert t["warnings"] == ["L3 agents (admin only) unavailable: admin only",
                             "Volume details unavailable: not yours"]
    # Each interface owner is searched on the network.
    owners = {dict(c[1]).get("device_owner") for c in calls if c[0] == "ports" and dict(c[1]).get("network_id")}
    assert owners >= {"network:router_interface", "network:router_interface_distributed",
                      "network:ha_router_replicated_interface", "network:dhcp"}

    # And the view model draws it.
    view = viewmodel.build(t)
    assert _chips(view["routers"][0]) == ["gw-chassis · gateway"]
    assert _chips(view["networks"][0]["subnets"][0]) == ["DHCP net-1"]
    assert view["volumes"][1]["sub"] == "details unavailable"


def test_topology_without_hypervisor_access(backend_for):
    backend, _ = backend_for(servers=[_server(**{"OS-EXT-SRV-ATTR:hypervisor_hostname": None,
                                                 "OS-EXT-SRV-ATTR:host": None, "image": ""})])
    t = backend.topology(SID)
    assert t["hypervisor"] is None and t["aggregates"] == [] and t["image"] is None


def test_name_pattern_escapes_only_metacharacters():
    from instance_viz.backend import name_pattern

    assert name_pattern("web-01") == "^[wW][eE][bB]-01$"
    assert name_pattern("A.1 (2)") == r"^[aA]\.1 \(2\)$"
