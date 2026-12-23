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

"""The instance search tool (address_viz): backend (against a fake SDK connection), mock and pages."""

import re
from types import SimpleNamespace as NS

import pytest

from address_viz import backend as addr_backend
from address_viz.backend import AddressBackend, InvalidQuery, name_candidates, parse
from address_viz.mock import MockBackend
from instance_viz.mock import _APP_A, _APP_B, _WEB01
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


def _server(sid, name, project, user, addrs, **extra):
    return Res(id=sid, name=name, status="ACTIVE", tenant_id=project, user_id=user,
               addresses={"net": [{"addr": a} for a in addrs]}, adminPass="secret", **extra)


class FakeConn:
    def __init__(self, ports=(), fips=(), servers=(), users=None, projects=None, all_projects=True):
        self.port_list, self.fip_list = list(ports), list(fips)
        self.server_map = {s.id: s for s in servers}
        self.users, self.projects = users or {}, projects or {}
        self.all_projects = all_projects
        self.name_queries = []
        conn = self

        class Network:
            def ports(self, fixed_ips):
                ip = fixed_ips[0].split("=", 1)[1]
                return [p for p in conn.port_list if any(f["ip_address"] == ip for f in p.fixed_ips)]

            def ips(self, floating_ip_address):
                return [f for f in conn.fip_list if f.floating_ip_address == floating_ip_address]

            def get_port(self, port_id):
                for p in conn.port_list:
                    if p.id == port_id:
                        return p
                raise NotFoundException(port_id)

        class Compute:
            def get_server(self, sid):
                if sid not in conn.server_map:
                    raise NotFoundException(sid)
                return conn.server_map[sid]

            def servers(self, name, all_projects=False):
                conn.name_queries.append((name, all_projects))
                if all_projects and not conn.all_projects:
                    raise ForbiddenException("forbidden")
                rx = re.compile(name)
                return [s for s in conn.server_map.values() if rx.search(s.name)]

        class Identity:
            def get_user(self, uid):
                if uid not in conn.users:
                    raise ForbiddenException("no")
                return NS(name=conn.users[uid])

            def get_project(self, pid):
                if pid not in conn.projects:
                    raise ForbiddenException("no")
                return NS(name=conn.projects[pid])

        self.network, self.compute, self.identity = Network(), Compute(), Identity()


def _port(pid, ip, owner="compute:nova", device="s1"):
    return Res(id=pid, fixed_ips=[{"ip_address": ip, "subnet_id": "sub"}], device_owner=owner, device_id=device)


def _backend(conn, dns=None):
    b = AddressBackend(FakeClient(conn))
    b.resolve = lambda host: (dns[host], None) if dns and host in dns else ([], f"DNS: {host!r} did not resolve.")
    return b


# -- parsing --------------------------------------------------------------------

@pytest.mark.parametrize("query,expected", [
    ("10.0.0.5", ("ip", "10.0.0.5")),
    (" fd00::0001 ", ("ip", "fd00::1")),
    ("web-01.example.com.", ("dns", "web-01.example.com")),
    ("my_vm", ("dns", "my_vm")),
])
def test_parse(query, expected):
    assert parse(query) == expected


@pytest.mark.parametrize("query", ["", "   ", "a b", "-bad", "x" * 300, "web;rm"])
def test_parse_rejects(query):
    with pytest.raises(InvalidQuery):
        parse(query)


def test_name_candidates():
    assert name_candidates("web-01.example.com") == ["web-01.example.com", "web-01"]
    assert name_candidates("web-01") == ["web-01"]


# -- backend --------------------------------------------------------------------

def test_fixed_ip_maps_to_instance_with_owner_and_project():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5")],
                    servers=[_server("s1", "web", "proj1", "u1", ["10.0.0.5"])],
                    users={"u1": "alice"}, projects={"proj1": "web-team"})
    r = _backend(conn).find("10.0.0.5")
    assert r["kind"] == "ip" and r["addresses"] == ["10.0.0.5"]
    assert r["instances"] == [{
        "id": "s1", "name": "web", "status": "ACTIVE", "user_id": "u1", "user_name": "alice",
        "project_id": "proj1", "project_name": "web-team", "addresses": ["10.0.0.5"],
        "matched_by": ["fixed IP 10.0.0.5"], "deleted": False, "deleted_at": None, "baremetal_node": None}]
    assert conn.name_queries == []  # no name search for an IP


def test_same_ip_on_several_instances_lists_all():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5", device="s1"), _port("p2", "10.0.0.5", device="s2")],
                    servers=[_server("s1", "b", "p", "u", []), _server("s2", "a", "p", "u", [])])
    r = _backend(conn).find("10.0.0.5")
    assert [i["id"] for i in r["instances"]] == ["s2", "s1"]  # sorted by name
    assert all(i["user_name"] is None and i["project_name"] is None for i in r["instances"])  # Keystone forbade


def test_floating_ip_and_non_instance_ports():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5"), _port("r1", "10.0.0.1", owner="network:router_interface",
                                                          device="router")],
                    fips=[Res(id="f1", floating_ip_address="203.0.113.9", port_id="p1"),
                          Res(id="f2", floating_ip_address="203.0.113.10", port_id=None)],
                    servers=[_server("s1", "web", "p", "u", [])])
    b = _backend(conn)
    assert b.find("203.0.113.9")["instances"][0]["matched_by"] == ["floating IP 203.0.113.9"]
    r = b.find("10.0.0.1")
    assert r["instances"] == [] and "network:router_interface" in r["notes"][0]
    assert "isn't associated" in b.find("203.0.113.10")["notes"][0]


def test_hostname_resolves_and_matches_names():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5", device="s1")],
                    servers=[_server("s1", "web-01", "p", "u", ["10.0.0.5"]),
                             _server("s2", "WEB-01", "p", "u", []),
                             _server("s3", "web-011", "p", "u", [])])
    r = _backend(conn, dns={"web-01.example.com": ["10.0.0.5"]}).find("web-01.example.com")
    assert r["kind"] == "dns" and r["addresses"] == ["10.0.0.5"] and r["dns_error"] is None
    found = {i["id"]: i["matched_by"] for i in r["instances"]}
    assert found == {"s1": ["fixed IP 10.0.0.5", "name"], "s2": ["name"]}  # case-insensitive, whole name only


def test_unresolvable_hostname_still_matches_name_and_falls_back_to_own_project():
    conn = FakeConn(servers=[_server("s1", "db", "p", "u", [])], all_projects=False)
    r = _backend(conn).find("db")
    assert [i["id"] for i in r["instances"]] == ["s1"]
    assert "did not resolve" in r["dns_error"]
    assert conn.name_queries[-1][1] is False


def test_deleted_instance_becomes_a_note():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5", device="gone")])
    r = _backend(conn).find("10.0.0.5")
    assert r["instances"] == [] and "no longer exists" in r["notes"][0]


def test_server_secrets_never_leave_backend():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5")], servers=[_server("s1", "web", "p", "u", [])])
    assert "secret" not in repr(_backend(conn).find("10.0.0.5"))


def test_resolve_dns_reports_failure(monkeypatch):
    def fail(*a, **k):
        raise addr_backend.socket.gaierror(-2, "Name or service not known")
    monkeypatch.setattr(addr_backend.socket, "getaddrinfo", fail)
    assert addr_backend.resolve_dns("nope.example") == ([], "DNS: 'nope.example' did not resolve "
                                                            "(Name or service not known).")


# -- pages ----------------------------------------------------------------------

@pytest.fixture
def client():
    return create_app(mock=True).test_client()


def test_index_without_query(client):
    r = client.get("/address/")
    assert r.status_code == 200 and "IP address or host name" in r.get_data(as_text=True)


def test_unique_match_links_to_instance_tool(client):
    r = client.get("/address/?q=203.0.113.40")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "1 instance matches" in html
    assert f'href="/instance/?q={_WEB01}"' in html
    assert "web-01" in html and "alice" in html and "web-team" in html


def test_ambiguous_match_lists_every_instance(client):
    for query in ("10.20.0.8", "app"):
        html = client.get(f"/address/?q={query}").get_data(as_text=True)
        assert "2 instances match" in html, query
        assert f"/instance/?q={_APP_A}" in html and f"/instance/?q={_APP_B}" in html
        assert "alice" in html and "bob" in html and "batch" in html


def test_hostname_in_mock(client):
    data = client.get("/address/api/lookup?q=web-01.cloud.example.com").get_json()
    assert data["addresses"] == ["10.10.0.15"]
    assert data["instances"][0]["matched_by"] == ["fixed IP 10.10.0.15", "name"]


def test_dns_error_shown_only_without_matches(client):
    assert "did not resolve" not in client.get("/address/?q=app").get_data(as_text=True)
    r = client.get("/address/?q=nothing.example.com")
    assert r.status_code == 404 and "did not resolve" in r.get_data(as_text=True)


def test_statuses(client):
    assert client.get("/address/api/lookup?q=").status_code == 400
    assert client.get("/address/?q=not%20valid").status_code == 400
    r = client.get("/address/api/lookup?q=10.10.0.1")
    assert r.status_code == 404 and "not an instance" in r.get_json()["notes"][0]


def test_openstack_failure_resets_connection():
    class Broken(MockBackend):
        resets = 0

        def find(self, query, mode="address", deleted=False):
            raise RuntimeError("boom")

        def reset(self):
            Broken.resets += 1

    c = create_app(backends={"address": Broken()}, tools=["address"]).test_client()
    r = c.get("/address/api/lookup?q=10.0.0.1")
    assert r.status_code == 502 and "boom" in r.get_json()["error"] and Broken.resets == 1


def test_no_link_without_instance_tool():
    c = create_app(mock=True, tools=["address"]).test_client()
    html = c.get("/address/?q=10.10.0.15").get_data(as_text=True)
    assert _WEB01 in html and "/instance/" not in html


def test_mock_matches_backend_keys():
    conn = FakeConn(ports=[_port("p1", "10.0.0.5")], servers=[_server("s1", "web", "p", "u", [])])
    real = _backend(conn).find("10.0.0.5")
    mock = MockBackend().find("10.10.0.15")
    assert set(real) == set(mock)
    assert set(real["instances"][0]) == set(mock["instances"][0])


# -- name regex mode ------------------------------------------------------------

class ListingCompute:
    """Only what regex mode uses: the ID-and-name listing and get_server."""

    def __init__(self, servers, all_projects=True):
        self.server_map = {s.id: s for s in servers}
        self.all_projects, self.listings = all_projects, []

    def servers(self, details=True, all_projects=False):
        self.listings.append((details, all_projects))
        if all_projects and not self.all_projects:
            raise ForbiddenException("forbidden")
        return [NS(id=s.id, name=s.name) for s in self.server_map.values()]

    def get_server(self, sid):
        return self.server_map[sid]


def _regex_backend(names, all_projects=True):
    servers = [_server(f"s{i}", n, "p", "u", []) for i, n in enumerate(names)]
    conn = FakeConn()
    conn.compute = ListingCompute(servers, all_projects)
    return _backend(conn), conn.compute


def test_regex_searches_names_ignoring_case():
    b, compute = _regex_backend(["web-01", "WEB-02", "old-web", "db-01", "web-x"])
    r = b.find(r"^web-\d+$", "regex")
    assert r["kind"] == "regex" and r["addresses"] == []
    assert [i["name"] for i in r["instances"]] == ["web-01", "WEB-02"]
    assert all(i["matched_by"] == ["name regex"] for i in r["instances"])
    assert compute.listings == [(False, True)]  # one ID-and-name listing of every project
    assert [i["name"] for i in b.find("web", "regex")["instances"]] == ["old-web", "web-01", "WEB-02", "web-x"]


def test_regex_falls_back_to_own_project():
    b, compute = _regex_backend(["web-01"], all_projects=False)
    assert len(b.find("web", "regex")["instances"]) == 1
    assert compute.listings == [(False, True), (False, False)]


def test_regex_caps_matches_with_a_note(monkeypatch):
    monkeypatch.setattr(addr_backend, "MAX_REGEX_MATCHES", 3)
    b, _ = _regex_backend([f"vm-{n}" for n in range(5)])
    r = b.find("^vm", "regex")
    assert [i["name"] for i in r["instances"]] == ["vm-0", "vm-1", "vm-2"]
    assert r["notes"] == ["5 instances match; showing the first 3 by name. Narrow the expression to see the rest."]


@pytest.mark.parametrize("pattern", ["", "web(", "[a-", "x" * 201, "a\tb"])
def test_regex_rejects_bad_patterns(pattern):
    with pytest.raises(InvalidQuery):
        addr_backend.compile_pattern(pattern)


def test_unknown_mode_is_rejected():
    with pytest.raises(InvalidQuery):
        _regex_backend([])[0].find("web", "glob")


def test_regex_pages(client):
    r = client.get("/address/?q=%5E(web%7Capp)&mode=regex")  # ^(web|app)
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "3 instances match" in html
    assert '<option value="regex" selected>' in html
    assert html.count("<td class=\"small\">name regex</td>") == 3
    data = client.get("/address/api/lookup?q=batch&mode=regex").get_json()
    assert [i["name"] for i in data["instances"]] == ["batch-01", "batch-02", "batch-03", "batch-04"]
    bad = client.get("/address/api/lookup?q=web(&mode=regex")
    assert bad.status_code == 400 and "not a valid regular expression" in bad.get_json()["error"]
    assert client.get("/address/api/lookup?q=zzz&mode=regex").status_code == 404
    assert client.get("/address/api/lookup?q=web&mode=glob").status_code == 400
    # Address mode stays the default, and regex characters are still invalid there.
    assert client.get("/address/api/lookup?q=%5Eapp").status_code == 400


# -- copy buttons and CSV export ---------------------------------------------------

def test_copy_buttons_and_export_link(client):
    html = client.get("/address/?q=10.20.0.8").get_data(as_text=True)
    assert html.count('<button type="button" class="copy" data-copy="') == 2
    assert f'data-copy="{_APP_A}"' in html and f'data-copy="{_APP_B}"' in html
    export = '<a href="/address/export.csv?q=10.20.0.8&amp;mode=address" download>Export to CSV</a>'
    assert export in html and html.index(export) > html.index("</table>")  # below the results
    assert html.count('<svg class="icon" viewBox="0 0 32 32"') == 2 and 'fill="currentColor"' in html
    assert 'aria-label="Copy instance ID ' in html
    assert re.search(r'src="/static/copy\.js\?v=\d+"', html)  # the suite's shared copy script
    assert client.get("/static/copy.js").status_code == 200


def test_csv_export(client):
    import csv
    import io
    r = client.get("/address/export.csv?q=%5E(web%7Capp)&mode=regex")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    assert r.headers["Content-Disposition"] == 'attachment; filename="instances-web_app.csv"'
    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert [row["instance_name"] for row in rows] == ["app", "app", "web-01"]
    web = rows[-1]
    assert web["instance_id"] == _WEB01 and web["owner"] == "alice" and web["project"] == "web-team"
    assert web["addresses"] == "10.10.0.15 10.30.0.21 203.0.113.40 fd00:10::15"
    assert web["matched_by"] == "name regex"
    empty = client.get("/address/export.csv?q=10.99.0.1")
    assert empty.status_code == 200 and empty.get_data(as_text=True).startswith("instance_id,instance_name,owner")
    assert empty.get_data(as_text=True).count("\r\n") == 1
    bad = client.get("/address/export.csv?q=web(&mode=regex")
    assert bad.status_code == 400 and bad.mimetype == "text/plain"


def test_csv_neutralises_formulas():
    from address_viz import to_csv
    text = to_csv([{"id": "x", "name": "=HYPERLINK(1)", "user_name": "-1+1", "matched_by": ["name"]}])
    assert "'=HYPERLINK(1)" in text and "'-1+1" in text


# -- result cache for the CSV export ------------------------------------------------

class CountingMock(MockBackend):
    def __init__(self):
        self.calls = []

    def find(self, query, mode="address", deleted=False):
        self.calls.append((query, mode) + (("deleted",) if deleted else ()))
        return super().find(query, mode, deleted)


def test_csv_export_uses_the_cached_search(tmp_path, monkeypatch):
    import address_viz
    from address_viz.cache import ResultCache

    backend = CountingMock()

    def app_with(cache):
        """One gunicorn worker: its own app and cache object, the same cache directory."""
        monkeypatch.setattr(address_viz, "make_cache", lambda b: cache)
        return create_app(backends={"address": backend}, tools=["address"]).test_client()

    page_worker, export_worker = (app_with(ResultCache(str(tmp_path), 600, "cloud|region")) for _ in range(2))

    assert page_worker.get("/address/?q=10.20.0.8").status_code == 200
    assert backend.calls == [("10.20.0.8", "address")]
    r = export_worker.get("/address/export.csv?q=10.20.0.8&mode=address")  # another worker, same files
    assert r.status_code == 200 and r.get_data(as_text=True).count("\r\n") == 3
    assert backend.calls == [("10.20.0.8", "address")]  # no second search
    # Not cached yet (another query or mode): searches, then caches.
    export_worker.get("/address/export.csv?q=app&mode=regex")
    export_worker.get("/address/export.csv?q=app&mode=regex")
    assert backend.calls[1:] == [("app", "regex")]
    # A 404 is cached too; errors are not.
    page_worker.get("/address/?q=10.99.0.1")
    export_worker.get("/address/export.csv?q=10.99.0.1")
    assert backend.calls.count(("10.99.0.1", "address")) == 1
    export_worker.get("/address/export.csv?q=web(&mode=regex")
    export_worker.get("/address/export.csv?q=web(&mode=regex")
    assert backend.calls.count(("web(", "regex")) == 2
    # Include deleted is a different search, cached separately.
    page_worker.get("/address/?q=10.20.0.8&deleted=1")
    export_worker.get("/address/export.csv?q=10.20.0.8&mode=address&deleted=1")
    assert backend.calls.count(("10.20.0.8", "address", "deleted")) == 1


def test_cache_expiry_scope_and_files(tmp_path):
    import os
    import stat

    from address_viz.cache import SUBDIR, ResultCache

    cache = ResultCache(str(tmp_path), 600, "cloud-a|r1")
    cache.put("address", "10.0.0.1", {"result": {"instances": [1]}, "status": 200})
    assert cache.get("address", "10.0.0.1") == {"result": {"instances": [1]}, "status": 200}
    assert cache.get("regex", "10.0.0.1") is None
    assert ResultCache(str(tmp_path), 600, "cloud-b|r1").get("address", "10.0.0.1") is None  # other cloud
    files = [f for f in os.listdir(tmp_path / SUBDIR)]
    assert len(files) == 1 and files[0].endswith(".json") and "10.0.0.1" not in files[0]
    assert stat.S_IMODE(os.stat(tmp_path / SUBDIR / files[0]).st_mode) == 0o600
    old = 1_000_000
    os.utime(tmp_path / SUBDIR / files[0], (old, old))
    assert cache.get("address", "10.0.0.1") is None  # expired
    cache._purged = 0
    cache.put("address", "other", {"result": {}, "status": 404})  # sweeps the stale file
    assert len(os.listdir(tmp_path / SUBDIR)) == 1


def test_cache_off_and_memory_fallback(tmp_path):
    import os

    from address_viz.cache import ResultCache

    off = ResultCache(str(tmp_path), 0, "")
    off.put("address", "q", {"status": 200})
    assert off.get("address", "q") is None and not (tmp_path / "instance-search").exists()

    blocked = tmp_path / "file"
    blocked.write_text("not a directory")
    mem = ResultCache(str(blocked), 600, "")
    assert mem.problem and not mem.on_disk
    mem.put("address", "q", {"status": 200})
    assert mem.get("address", "q") == {"status": 200}


@pytest.mark.parametrize("value,minutes", [(None, 10.0), ("3", 3.0), ("0", 0.0), ("-1", 0.0), ("x", 10.0)])
def test_cache_minutes(monkeypatch, value, minutes):
    from address_viz.cache import cache_minutes

    if value is None:
        monkeypatch.delenv("OSVIZ_SEARCH_CACHE_MINUTES", raising=False)
    else:
        monkeypatch.setenv("OSVIZ_SEARCH_CACHE_MINUTES", value)
    assert cache_minutes() == minutes


# -- include deleted ---------------------------------------------------------------

def _deleted_server(sid, name, addrs, deleted_at="2026-11-02T14:05:11.000000", **extra):
    server = _server(sid, name, "proj1", "u1", addrs, **{"OS-SRV-USG:terminated_at": deleted_at, **extra})
    server._data["status"] = server.status = "DELETED"
    return server


class DeletedCompute:
    """Wraps a FakeConn's compute: ``deleted_only`` listings come from ``deleted`` and are recorded."""

    def __init__(self, live, deleted, forbidden=False):
        self.live, self.deleted, self.forbidden, self.queries = live, deleted, forbidden, []

    def get_server(self, sid):
        return self.live.get_server(sid)

    def servers(self, details=True, deleted_only=False, **filters):
        if not deleted_only:
            return self.live.servers(**filters)
        self.queries.append({"details": details, **filters})
        if self.forbidden:
            raise ForbiddenException("forbidden")
        found = list(self.deleted)
        for key, value in filters.items():
            if key == "all_projects":
                assert value is True
            elif key == "id":
                found = [s for s in found if s.id == value]
            elif key == "name":
                found = [s for s in found if re.search(value, s.name)]
            else:  # ipv4_address / ipv6_address: Nova's regex over the recorded addresses
                found = [s for s in found if any(re.search(value, a["addr"]) for a in s.addresses["net"])]
        return [NS(id=s.id, name=s.name) for s in found] if not details else found


def _with_deleted(conn, deleted, forbidden=False):
    conn.compute = DeletedCompute(conn.compute, deleted, forbidden)
    return conn


def test_address_finds_live_and_deleted_instances_that_had_it():
    conn = _with_deleted(FakeConn(ports=[_port("p1", "10.0.0.5")], servers=[_server("s1", "web", "proj1", "u1",
                                                                                     ["10.0.0.5"])],
                                  users={"u1": "alice"}, projects={"proj1": "web-team"}),
                         [_deleted_server("d1", "web", ["10.0.0.5"], "2026-01-01T00:00:00.000000"),
                          _deleted_server("d2", "web", ["10.0.0.5"], "2026-06-01T00:00:00.000000"),
                          _deleted_server("d3", "web", ["10.0.0.50"])])
    b = _backend(conn)
    assert [i["id"] for i in b.find("10.0.0.5")["instances"]] == ["s1"]
    assert conn.compute.queries == []  # not asked for
    r = b.find("10.0.0.5", deleted=True)
    assert [i["id"] for i in r["instances"]] == ["s1", "d2", "d1"]  # live first, then newest deleted
    d2 = r["instances"][1]
    assert d2["deleted"] is True and d2["deleted_at"] == "2026-06-01T00:00:00.000000"
    assert d2["matched_by"] == ["recorded address 10.0.0.5"] and d2["user_name"] == "alice"
    assert "secret" not in repr(r)
    assert conn.compute.queries == [{"details": True, "all_projects": True, "ipv4_address": r"^10\.0\.0\.5$"}]


def test_ipv6_address_and_names_of_deleted_instances():
    conn = _with_deleted(FakeConn(), [_deleted_server("d1", "DB", ["fd00::5"])])
    assert [i["id"] for i in _backend(conn).find("fd00::5", deleted=True)["instances"]] == ["d1"]
    assert "ipv6_address" in conn.compute.queries[0]
    r = _backend(conn, dns={"db.example.com": ["10.9.9.9"]}).find("db.example.com", deleted=True)
    assert [(i["id"], i["matched_by"]) for i in r["instances"]] == [("d1", ["name"])]


def test_port_of_a_deleted_instance_shows_its_row_not_a_note():
    conn = _with_deleted(FakeConn(ports=[_port("p1", "10.0.0.5", device="d1")]),
                         [_deleted_server("d1", "web", ["10.0.0.5"])])
    r = _backend(conn).find("10.0.0.5", deleted=True)
    assert r["notes"] == []
    assert r["instances"][0]["matched_by"] == ["fixed IP 10.0.0.5", "recorded address 10.0.0.5"]


def test_regex_includes_deleted_instances():
    b, compute = _regex_backend(["web-01"])
    deleted = DeletedCompute(compute, [_deleted_server("d1", "web-00", []), _deleted_server("d2", "db", [])])
    b.conn.compute = deleted
    r = b.find("^web", "regex", deleted=True)
    assert [(i["name"], i["deleted"]) for i in r["instances"]] == [("web-00", True), ("web-01", False)]
    assert deleted.queries == [{"details": False, "all_projects": True},
                               {"details": True, "all_projects": True, "id": "d1"}]


def test_deleted_listing_forbidden_becomes_a_note():
    conn = _with_deleted(FakeConn(ports=[_port("p1", "10.0.0.5")], servers=[_server("s1", "web", "p", "u", [])]),
                         [], forbidden=True)
    r = _backend(conn).find("10.0.0.5", deleted=True)
    assert [i["id"] for i in r["instances"]] == ["s1"]
    assert r["notes"] == [addr_backend.DELETED_FORBIDDEN]


def test_include_deleted_pages(client):
    html = client.get("/address/?q=10.10.0.15").get_data(as_text=True)
    assert "d0d0d0d0-0000-4000-8000-000000000001" not in html and 'name="deleted" value="1">' in html
    r = client.get("/address/?q=10.10.0.15&deleted=1")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "2 instances match" in html and 'value="1" checked>' in html
    assert html.count('class="deleted"') == 1 and "2026-11-02 14:05:11" in html
    # The deleted row links to neither the instance tool nor the console.
    assert "/instance/?q=d0d0d0d0" not in html and "/console/d0d0d0d0" not in html
    assert "export.csv?q=10.10.0.15&amp;mode=address&amp;deleted=1" in html
    only = client.get("/address/api/lookup?q=legacy-db&deleted=1").get_json()
    assert [(i["name"], i["deleted"]) for i in only["instances"]] == [("legacy-db", True)]
    assert client.get("/address/api/lookup?q=legacy-db").status_code == 404
    csv_text = client.get("/address/export.csv?q=10.10.0.15&deleted=1").get_data(as_text=True)
    assert "deleted_at" in csv_text.splitlines()[0] and "2026-11-02T14:05:11" in csv_text


def test_mock_deleted_rows_match_backend_keys():
    conn = _with_deleted(FakeConn(), [_deleted_server("d1", "web", ["10.0.0.5"])])
    real = _backend(conn).find("10.0.0.5", deleted=True)
    mock = MockBackend().find("10.50.0.7", deleted=True)
    assert set(real["instances"][0]) == set(mock["instances"][0])
