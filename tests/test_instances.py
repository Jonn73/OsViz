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

from types import SimpleNamespace as NS

import pytest

from octavia_viz import viewmodel
from octavia_viz.mock import MockBackend
from osviz import create_app

from .conftest import FakeClient

port_mod = pytest.importorskip("openstack.network.v2.port")
server_mod = pytest.importorskip("openstack.compute.v2.server")
from octavia_viz.backend import OpenStackBackend  # noqa: E402

LB = {"vip_network_id": "vipnet"}


def _port(pid, ip, net="vipnet", owner="compute:nova", device="srv1"):
    return port_mod.Port(_synchronized=True, id=pid, network_id=net, device_owner=owner,
                         device_id=device, fixed_ips=[{"ip_address": ip}])


def _server(sid="srv1", **kw):
    return server_mod.Server(_synchronized=True, id=sid, name=f"vm-{sid}", status="ACTIVE",
                             user_data="c2VjcmV0", admin_password="hunter2", **kw)


def _backend(ports, servers=None, port_exc=None, server_exc=None):
    calls = {"ports": [], "servers": []}

    def list_ports(**query):
        calls["ports"].append(query)
        if port_exc:
            raise port_exc
        return [p for p in ports if p.fixed_ips[0]["ip_address"] in query["fixed_ips"][0]]

    def get_server(sid):
        calls["servers"].append(sid)
        if server_exc:
            raise server_exc
        return (servers or {})[sid]

    b = OpenStackBackend(FakeClient(NS(network=NS(ports=list_ports), compute=NS(get_server=get_server))))
    return b, calls


def _collect():
    warnings = []
    return warnings, lambda label, exc: warnings.append(label)


def test_finds_instance_and_strips_secrets():
    b, calls = _backend([_port("p1", "10.0.0.1")], {"srv1": _server()})
    warnings, warn = _collect()
    res = b.member_backend({"address": "10.0.0.1", "subnet_id": "sub1"}, LB, {}, warn)
    assert calls["ports"] == [{"fixed_ips": ["ip_address=10.0.0.1", "subnet_id=sub1"]}]
    assert [s["name"] for s in res["instances"]] == ["vm-srv1"]
    srv = res["instances"][0]
    assert "OS-EXT-SRV-ATTR:user_data" not in srv and "adminPass" not in srv
    assert res["note"] is None and res["error"] is None and not warnings


def test_server_cached_across_members():
    b, calls = _backend([_port("p1", "10.0.0.1"), _port("p2", "10.0.0.2")], {"srv1": _server()})
    cache, (_, warn) = {}, _collect()
    b.member_backend({"address": "10.0.0.1"}, LB, cache, warn)
    b.member_backend({"address": "10.0.0.2"}, LB, cache, warn)
    assert calls["servers"] == ["srv1"]


def test_no_port():
    b, _ = _backend([])
    res = b.member_backend({"address": "192.0.2.1"}, LB, {}, _collect()[1])
    assert res["ports"] == [] and res["instances"] == [] and "No Neutron port" in res["note"]


def test_port_without_instance():
    b, calls = _backend([_port("p1", "10.0.0.1", owner="network:router_interface", device="r1")])
    res = b.member_backend({"address": "10.0.0.1"}, LB, {}, _collect()[1])
    assert res["instances"] == [] and "not attached to an instance" in res["note"]
    assert calls["servers"] == []


def test_ambiguous_prefers_vip_network():
    ports = [_port("p1", "10.0.0.1", net="other", device="a"), _port("p2", "10.0.0.1", device="b")]
    b, _ = _backend(ports, {"a": _server("a"), "b": _server("b")})
    res = b.member_backend({"address": "10.0.0.1"}, LB, {}, _collect()[1])
    assert [p["id"] for p in res["ports"]] == ["p2"]
    assert [s["id"] for s in res["instances"]] == ["b"]


def test_ambiguous_elsewhere_lists_all_candidates():
    ports = [_port("p1", "10.0.0.1", net="n1", device="a"), _port("p2", "10.0.0.1", net="n2", device="b")]
    b, _ = _backend(ports, {"a": _server("a"), "b": _server("b")})
    res = b.member_backend({"address": "10.0.0.1"}, LB, {}, _collect()[1])
    assert len(res["instances"]) == 2 and "all candidates" in res["note"]


def test_failures_become_errors_not_exceptions():
    b, _ = _backend([], port_exc=PermissionError("403"))
    warnings, warn = _collect()
    res = b.member_backend({"address": "10.0.0.1"}, LB, {}, warn)
    assert "Port lookup failed" in res["error"] and warnings == ["Neutron port lookup for members"]

    b, _ = _backend([_port("p1", "10.0.0.1")], server_exc=PermissionError("403"))
    warnings, warn = _collect()
    res = b.member_backend({"address": "10.0.0.1"}, LB, {}, warn)
    assert res["instances"] == [] and "lookup failed" in res["error"]
    assert warnings == ["Nova instance lookup for members"]


def _members(horizon=None):
    d = viewmodel.build(MockBackend().lookup(["192.0.2.1"])[0], horizon)
    return {m["title"]: m for g in d["groups"] for m in g["members"]}


def test_member_cards_have_instance_sections():
    members = _members()
    web3 = members["web-03"]
    assert [s["id"] for s in web3["sections"]] == ["details", "instance", "instance-raw", "port"]
    assert {"key": "Instance", "value": "web-03 (SHUTOFF)"} in web3["facts"]
    summary = {r["key"]: r["value"] for r in web3["sections"][1]["items"][0]["rows"]}
    assert summary["power state"] == "SHUTDOWN" and summary["compute host"] == "compute-01"
    assert {"key": "Instance", "value": "not found"} in members["api-dr"]["facts"]
    assert "backend" not in {r["key"] for r in web3["sections"][0]["items"][0]["rows"]}
    assert web3["links"] == []


def test_horizon_links():
    web1 = _members("https://horizon.example.com/dashboard/")["web-01"]
    assert web1["links"] == [{"label": "Horizon",
                              "href": "https://horizon.example.com/dashboard/project/instances/"
                                      "5e5e5e5e-0000-4000-8000-000000000001/"}]


def test_page_renders_instance_links(monkeypatch):
    monkeypatch.setenv("OSVIZ_HORIZON_URL", "https://horizon.example.com")
    html = create_app(backends={"octavia": MockBackend()}, tools=["octavia"]).test_client().get("/octavia/?q=192.0.2.10").get_data(as_text=True)
    assert html.count(">Instance</a>") == 7
    assert 'href="https://horizon.example.com/project/instances/' in html
    assert "compute-01.example.com" in html
