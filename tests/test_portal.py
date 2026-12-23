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

import pytest

from osviz import create_app, tools


@pytest.fixture
def client():
    return create_app(mock=True).test_client()


def test_portal_lists_every_tool(client):
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    cards = re.findall(r'<a class="tool-card" href="([^"]+)"', html)
    assert cards == ["/octavia/", "/aggregates/", "/flavors/", "/usage/", "/resources/", "/instance/", "/address/",
                     "/baremetal/", "/logs/", "/migrations/", "/networks/"]
    assert "Demo data" in html


@pytest.mark.parametrize("path,title", [("/octavia/", "Octavia Visualisation"),
                                        ("/aggregates/", "Aggregate Capacity"),
                                        ("/flavors/", "Flavours"),
                                        ("/usage/", "Hypervisor usage"),
                                        ("/resources/", "Resource Inventory"),
                                        ("/instance/", "Instance Network Visualisation"),
                                        ("/address/", "Instance Search"),
                                        ("/baremetal/", "Bare Metal"),
                                        ("/logs/", "Log search"),
                                        ("/migrations/", "Migration Status"),
                                        ("/networks/", "Provider Network Commands")])
def test_tools_share_nav_and_styles(client, path, title):
    html = client.get(path).get_data(as_text=True)
    assert title in html
    nav = html.split('<nav class="suite-nav"', 1)[1].split("</nav>", 1)[0]
    assert re.findall(r'href="([^"]+)"', nav) == ["/", "/octavia/", "/aggregates/", "/flavors/", "/usage/", "/resources/", "/instance/",
                                                      "/address/", "/baremetal/", "/logs/", "/migrations/", "/networks/"]
    assert re.search(rf'href="{path}"[^>]* aria-current="page"', nav)
    assert re.search(rf'href="{path}" data-loading="[^"]+"', nav)  # loading overlay message
    assert re.search(r'src="/static/loading\.js\?v=\d+"', html)
    assert re.search(r'href="/static/osviz\.css\?v=\d+"', html)
    assets = re.findall(r'(?:href|src)="(/[^"]+\.(?:css|js)(?:\?v=\d+)?)"', html)
    assert assets and all("?v=" in a for a in assets)  # every static URL is versioned
    for asset in assets:
        assert client.get(asset).status_code == 200, asset


def test_old_octavia_links_redirect(client):
    r = client.get("/?q=203.0.113.25")
    assert r.status_code == 302 and r.headers["Location"] == "/octavia/?q=203.0.113.25"


def test_tools_can_be_restricted():
    c = create_app(mock=True, tools=["aggregates"]).test_client()
    assert c.get("/octavia/").status_code == 404
    assert c.get("/aggregates/").status_code == 200
    assert c.get("/healthz").get_json() == {"status": "ok", "tools": ["aggregates"]}
    assert c.get("/?q=1.2.3.4").status_code == 200  # no octavia tool to redirect to


def test_one_shared_client(monkeypatch):
    pytest.importorskip("openstack")
    monkeypatch.setenv("OS_AUTH_URL", "https://keystone.example.com/v3")  # skip clouds.yaml checks
    app = create_app(mock=False)
    client = app.config["OSVIZ_CLIENT"]
    backends = [app.view_functions[f"{t.slug}.index"] for t in tools.load()]
    assert client is not None and len(backends) == 11
    # Every tool backend holds the same client (one set of credentials, one connection).
    held = {id(cell.cell_contents.client) for fn in backends for cell in fn.__closure__
            if hasattr(cell.cell_contents, "client")}
    assert held == {id(client)}


def test_registry_entries_are_complete():
    for tool in tools.load():
        assert tool.slug and tool.title and tool.nav and tool.description and tool.needs
        assert callable(tool.make_backend) and callable(tool.make_mock) and callable(tool.blueprint)


def test_static_urls_change_when_the_file_changes(tmp_path, monkeypatch):
    """A changed file gets a new URL, so browsers don't keep a cached old copy."""
    import os

    from osviz import static_version

    app = create_app(mock=True, tools=["address"])
    static = tmp_path / "address.js"
    static.write_text("x")
    os.utime(static, (1_000_000, 1_000_000))
    monkeypatch.setattr(app.blueprints["address"], "static_folder", str(tmp_path))
    with app.test_request_context():
        from flask import url_for
        assert url_for("address.static", filename="address.js") == "/address/static/address.js?v=1000000"
        os.utime(static, (2_000_000, 2_000_000))
        assert url_for("address.static", filename="address.js") == "/address/static/address.js?v=2000000"
        assert url_for("address.static", filename="missing.js") == "/address/static/missing.js"
        assert url_for("address.static", filename="../../etc/passwd").endswith("passwd")  # no v, no error
        assert "v=" not in url_for("address.index")
    values = {"filename": "x.js", "v": "pinned"}
    static_version(app, "static", values)
    assert values["v"] == "pinned"


def test_display_identifiers_and_cli():
    from osviz import display

    assert display.identifier("a1b2") == "a1b2" and display.identifier(7) == "7"
    assert display.identifier("two words") is None and display.identifier(True) is None
    assert display.identifier("") is None and display.identifier(["x"]) is None
    rows = {r["key"]: r["copy_text"] for r in display.rows(
        {"id": "x1", "network_id": "n1", "name": "web 1", "status": "ACTIVE", "host": "c1", "port_id": None})}
    assert rows == {"id": "x1", "network_id": "n1", "name": None, "status": None, "host": "c1", "port_id": None}
    assert display.cli("server", "show", "x y") == "openstack server show 'x y'"
    assert display.cli("server", "show", None) is None
