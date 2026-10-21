import socket

import pytest

from octavia_viz import create_app, viewmodel
from octavia_viz.mock import MockBackend
from octavia_viz.resolve import InvalidQuery, ResolutionError, resolve


@pytest.fixture
def client():
    return create_app(MockBackend()).test_client()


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
    assert client.get("/").status_code == 200
    r = client.get("/?q=192.0.2.10")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "web-prod-lb" in html and "api-pool" in html and "/healthz" in html
    assert 'class="toggle"' in html


def test_invalid_query_is_escaped(client):
    r = client.get("/?q=<b>x</b>")
    assert r.status_code == 400
    assert "<b>x</b>" not in r.get_data(as_text=True)


def test_api(client):
    r = client.get("/api/lookup?q=192.0.2.10")
    assert r.status_code == 200
    assert r.get_json()["topologies"][0]["loadbalancer"]["vip_address"] == "192.0.2.10"


class _Empty(MockBackend):
    def lookup(self, addresses):
        return []


def test_not_found():
    r = create_app(_Empty()).test_client().get("/?q=192.0.2.99")
    assert r.status_code == 404
    assert "No Octavia load balancer" in r.get_data(as_text=True)
