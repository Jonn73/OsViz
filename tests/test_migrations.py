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

"""The migration status tool: backend (against a fake SDK connection), view model and pages."""

import datetime
import re
from types import SimpleNamespace as NS

import pytest

from migration_viz import backend as be, viewmodel
from migration_viz.mock import MockBackend
from osviz import create_app

from .conftest import FakeClient

NOW = datetime.datetime(2026, 10, 27, 12, 0, 0, tzinfo=datetime.timezone.utc)


def _ts(seconds_ago):
    return (NOW - datetime.timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%S.000000")


@pytest.fixture
def client():
    return create_app(backends={"migrations": MockBackend()}, tools=["migrations", "instance"]).test_client()


# -- view model -------------------------------------------------------------------

@pytest.mark.parametrize("status,expected", [
    ("running", "running"), ("post-migrating", "running"), ("pre-migrating", "running"),
    ("queued", "queued"), ("accepted", "queued"),
    ("error", "failed"), ("failed", "failed"),
    ("finished", "waiting"), ("completed", "done"), ("confirmed", "done"), ("cancelled", "done"),
    ("something-new", "other"), (None, "other"),
])
def test_state(status, expected):
    assert viewmodel.state(status) == expected


@pytest.mark.parametrize("seconds,text", [(5, "5s"), (65, "1m 05s"), (3725, "1h 02m 05s"), (-3, "0s"),
                                          (None, "")])
def test_duration(seconds, text):
    assert viewmodel.duration(seconds) == text


def _m(n, status, created_ago, updated_ago, **extra):
    return {"uuid": f"m{n}", "instance_uuid": f"i{n}", "instance_name": f"vm{n}", "status": status,
            "migration_type": "live-migration", "source_compute": "c1", "source_node": "c1.example.com",
            "dest_compute": "c2", "dest_node": "c2.example.com",
            "created_at": _ts(created_ago), "updated_at": _ts(updated_ago), **extra}


def test_build_orders_groups_and_times():
    data = {"now": be.iso(NOW), "hours": 24, "warnings": [], "migrations": [
        _m(1, "completed", 7200, 7000), _m(2, "running", 60, 5), _m(3, "error", 500, 400),
        _m(4, "running", 3725, 5), _m(5, "queued", 30, 30), _m(6, "completed", 600, 500)]}
    view = viewmodel.build(data)
    assert [r["id"] for r in view["rows"]] == ["m4", "m2", "m5", "m3", "m6", "m1"]  # longest running first
    running = view["rows"][0]
    assert running["state"] == "running" and running["elapsed"] == "1h 02m 05s" and running["ticking"]
    assert running["created_iso"] == "2026-10-27T10:57:55+00:00"
    done = view["rows"][-1]
    assert done["elapsed"] == "3m 20s" and not done["ticking"]  # updated - created
    assert [(c["state"], c["count"]) for c in view["counts"]] == [
        ("running", 2), ("queued", 1), ("failed", 1), ("done", 2)]


def test_build_keeps_empty_headline_counts():
    view = viewmodel.build({"now": be.iso(NOW), "hours": 24, "migrations": []})
    assert [(c["state"], c["count"]) for c in view["counts"]] == [("running", 0), ("queued", 0), ("failed", 0)]


# -- backend --------------------------------------------------------------------------

class Res:
    def __init__(self, **data):
        self._data = data
        for k, v in data.items():
            setattr(self, k, v)

    def to_dict(self, **_):
        return dict(self._data)


class NotFoundException(Exception):
    pass


class ForbiddenException(Exception):
    pass


class FakeCompute:
    def __init__(self, migrations, servers, get_error=None):
        self._migrations, self._servers, self.get_error = migrations, servers, get_error
        self.queries, self.gets, self.lists = [], [], 0

    def migrations(self, **query):
        self.queries.append(query)
        return [Res(**m) for m in self._migrations]

    def get_server(self, uuid):
        self.gets.append(uuid)
        if self.get_error:
            raise self.get_error
        if uuid not in self._servers:
            raise NotFoundException(uuid)
        return NS(id=uuid, name=self._servers[uuid])

    def servers(self, details=True, all_projects=False):
        assert details is False and all_projects is True
        self.lists += 1
        return [NS(id=k, name=v) for k, v in self._servers.items()]


def _backend(compute, monkeypatch):
    monkeypatch.setattr(be, "utcnow", lambda: NOW)
    return be.MigrationBackend(FakeClient(NS(compute=compute)))


def test_recent_filters_window_and_names_instances(monkeypatch):
    compute = FakeCompute([
        {"uuid": "m1", "instance_uuid": "i1", "status": "running", "created_at": _ts(100), "updated_at": _ts(5)},
        {"uuid": "m2", "instance_uuid": "i2", "status": "completed", "created_at": _ts(90000),
         "updated_at": _ts(90000)},  # older than 24 h, returned by a cloud that ignores changes-since
        {"uuid": "m3", "instance_uuid": "gone", "status": "completed", "created_at": _ts(600),
         "updated_at": _ts(500)},
    ], {"i1": "db-01", "i2": "web-01"})
    data = _backend(compute, monkeypatch).recent()
    assert compute.queries == [{"changes_since": "2026-10-26T12:00:00Z"}]
    assert data["since"] == "2026-10-26T12:00:00Z" and data["now"] == "2026-10-27T12:00:00Z"
    assert [(m["uuid"], m["instance_name"]) for m in data["migrations"]] == [("m1", "db-01"), ("m3", None)]
    assert data["warnings"] == []


def test_instance_names_are_cached(monkeypatch):
    compute = FakeCompute([{"uuid": "m1", "instance_uuid": "i1", "status": "running",
                            "created_at": _ts(10), "updated_at": _ts(1)}], {"i1": "db-01"})
    b = _backend(compute, monkeypatch)
    b.recent()
    b.recent()
    assert compute.gets == ["i1"]


def test_many_unknown_instances_use_one_listing(monkeypatch):
    n = be.BULK_NAMES + 5
    migrations = [{"uuid": f"m{i}", "instance_uuid": f"i{i}", "status": "completed",
                   "created_at": _ts(100), "updated_at": _ts(50)} for i in range(n)]
    compute = FakeCompute(migrations, {f"i{i}": f"vm{i}" for i in range(n - 1)})  # the last was deleted
    data = _backend(compute, monkeypatch).recent()
    assert compute.lists == 1 and compute.gets == []
    assert data["migrations"][0]["instance_name"] == "vm0" and data["migrations"][-1]["instance_name"] is None


def test_name_lookup_refusal_warns_once_and_is_retried(monkeypatch):
    migrations = [{"uuid": f"m{i}", "instance_uuid": f"i{i}", "status": "running",
                   "created_at": _ts(100), "updated_at": _ts(5)} for i in range(3)]
    compute = FakeCompute(migrations, {}, get_error=ForbiddenException("Policy doesn't allow"))
    b = _backend(compute, monkeypatch)
    data = b.recent()
    assert len(compute.gets) == 1  # stops at the first refusal
    assert data["warnings"] == ["Some instance names are missing: Policy doesn't allow"]
    assert all(m["instance_name"] is None for m in data["migrations"])
    b.recent()
    assert len(compute.gets) == 2  # not cached, so tried again


# -- pages ------------------------------------------------------------------------------

def test_index_shows_states_colours_and_refresh(client):
    r = client.get("/migrations/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert 'data-url="/migrations/table" data-refresh="30"' in html
    assert '<meta http-equiv="refresh" content="30">' in html  # inside <noscript>
    rows = re.findall(r'<tr class="mig-(\w+)">', html)
    assert rows[:3] == ["running"] * 3 and rows[3:5] == ["queued"] * 2 and rows[5:7] == ["failed"] * 2
    # Running and queued rows carry a ticking timer; the longest-running live migration is first.
    assert re.search(r'<span class="elapsed" data-since="[^"]+">23m 0[0-9]s</span>', html)
    assert html.count('class="elapsed"') == 5
    assert 'href="/instance/?q=5e5e5e5e-0002-4000-8000-000000000001"' in html  # instance tool link
    assert "not found (deleted?)" in html and "not chosen yet" in html


def test_log_window():
    created, updated = NOW - datetime.timedelta(hours=1), NOW - datetime.timedelta(minutes=50)
    assert viewmodel.log_window(created, updated, False) == ("2026-10-27T10:45:00", "2026-10-27T11:25:00")
    assert viewmodel.log_window(created, updated, True) == ("2026-10-27T10:45:00", "")  # still running: until now
    assert viewmodel.log_window(None, updated, False) == ("", "")


def test_source_log_link_only_with_the_logs_tool(client):
    assert "Logs for this instance" not in client.get("/migrations/").get_data(as_text=True)
    c = create_app(backends={"migrations": MockBackend()}, tools=["migrations", "logs"]).test_client()
    html = c.get("/migrations/").get_data(as_text=True)
    links = re.findall(r'<a class="logs-link" href="([^"]+)"', html)
    assert len(links) == 12
    first = links[0].replace("&amp;", "&")  # the longest-running live migration
    assert re.fullmatch(r"/logs/\?host=compute-\d\d&q=[0-9a-f-]{36}&mode=text&range=custom"
                        r"&from=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d&to=", first), first
    finished = [u for u in links if not u.endswith("to=")]
    assert finished and all(re.search(r"&amp;to=\d{4}-", u) for u in finished)
    # The link's search runs: same host, the instance id as text, a custom range.
    from logs_viz.mock import MockBackend as Logs
    logs = Logs()
    app = create_app(backends={"migrations": MockBackend(), "logs": logs}, tools=["migrations", "logs"])
    assert app.test_client().get(first).status_code == 200
    host, _, text, start, end, _, mode = logs.searches[-1]
    assert (host, mode, end) == (first.split("host=")[1].split("&")[0], "text", "now") and len(text) == 36


def test_table_fragment_is_the_table_only(client):
    r = client.get("/migrations/table")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "<table" in html and "<html" not in html and "suite-nav" not in html


def test_api_and_error_status():
    data = create_app(backends={"migrations": MockBackend()}, tools=["migrations"]).test_client() \
        .get("/migrations/api/migrations").get_json()
    assert len(data["migrations"]) == 12 and data["hours"] == 24

    class Broken(MockBackend):
        resets = 0

        def recent(self, hours=24):
            raise RuntimeError("Policy doesn't allow os_compute_api:os-migrations:index")

        def reset(self):
            Broken.resets += 1

    c = create_app(backends={"migrations": Broken()}, tools=["migrations"]).test_client()
    r = c.get("/migrations/table")
    assert r.status_code == 502 and "os-migrations:index" in r.get_data(as_text=True)
    assert c.get("/migrations/").status_code == 502 and Broken.resets == 2


# -- one instance's history ------------------------------------------------------------

def test_history_queries_one_instance_and_filters_again(monkeypatch):
    compute = FakeCompute([
        {"uuid": "m1", "instance_uuid": "i1", "status": "completed", "created_at": _ts(90 * 86400),
         "updated_at": _ts(90 * 86400 - 60)},  # far older than 24 h: still listed
        {"uuid": "m2", "instance_uuid": "i2", "status": "completed", "created_at": _ts(60), "updated_at": _ts(30)},
    ], {"i1": "db-01"})
    data = _backend(compute, monkeypatch).history("i1")
    assert compute.queries == [{"server_id": "i1"}]  # sent as instance_uuid, without changes-since
    assert [(m["uuid"], m["instance_name"]) for m in data["migrations"]] == [("m1", "db-01")]
    assert data["instance_id"] == "i1" and data["hours"] is None


def test_history_is_newest_first_whatever_the_state():
    data = {"now": be.iso(NOW), "hours": None, "instance_id": "i1", "migrations": [
        _m(1, "completed", 7200, 7000), _m(2, "running", 60, 5), _m(3, "error", 500, 400)]}
    view = viewmodel.build(data)
    assert [r["id"] for r in view["rows"]] == ["m2", "m3", "m1"]
    assert view["instance_id"] == "i1" and view["instance_name"] == "vm2"


def test_history_page(client):
    from instance_viz.mock import _WEB01
    r = client.get(f"/migrations/instance/{_WEB01}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "Migration history of web-01" in html
    assert f'data-url="/migrations/instance/{_WEB01}/table"' in html
    assert len(re.findall(r'<tr class="mig-', html)) == 6  # the recent resize and five older ones
    assert "in total" in html and f'href="/instance/?q={_WEB01}"' in html
    frag = client.get(f"/migrations/instance/{_WEB01}/table").get_data(as_text=True)
    assert "<html" not in frag and frag.count('<tr class="mig-') == 6
    empty = client.get("/migrations/instance/00000000-0000-4000-8000-000000000000").get_data(as_text=True)
    assert "no migrations on record" in empty
    assert client.get("/migrations/instance/not-a-uuid").status_code == 404
    api = client.get(f"/migrations/api/instance/{_WEB01}").get_json()
    assert len(api["migrations"]) == 6 and api["instance_id"] == _WEB01


def test_instance_view_links_to_history_only_with_the_migrations_tool():
    from instance_viz.mock import _WEB01
    both = create_app(mock=True, tools=["instance", "migrations"]).test_client()
    html = both.get("/instance/?q=web-01").get_data(as_text=True)
    assert f'href="/migrations/instance/{_WEB01}"' in html and "Migration history" in html
    alone = create_app(mock=True, tools=["instance"]).test_client()
    assert "/migrations/instance/" not in alone.get("/instance/?q=web-01").get_data(as_text=True)


def test_instance_ids_have_copy_buttons(client):
    html = client.get("/migrations/").get_data(as_text=True)
    ids = set(re.findall(r'aria-label="Copy instance ID ([0-9a-f-]{36})"', html))
    assert ids and "/static/copy.js?v=" in html
    table = client.get("/migrations/table").get_data(as_text=True)
    assert set(re.findall(r'aria-label="Copy instance ID ([0-9a-f-]{36})"', table)) == ids
