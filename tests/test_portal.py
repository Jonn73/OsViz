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
    assert cards == ["/octavia/", "/aggregates/", "/usage/", "/instance/", "/address/", "/logs/", "/migrations/"]
    assert "Demo data" in html


@pytest.mark.parametrize("path,title", [("/octavia/", "Octavia Visualisation"),
                                        ("/aggregates/", "Aggregate Capacity"),
                                        ("/usage/", "Hypervisor usage"),
                                        ("/instance/", "Instance Network Visualisation"),
                                        ("/address/", "Instance Search"),
                                        ("/logs/", "Log search"),
                                        ("/migrations/", "Migration Status")])
def test_tools_share_nav_and_styles(client, path, title):
    html = client.get(path).get_data(as_text=True)
    assert title in html
    nav = html.split('<nav class="suite-nav"', 1)[1].split("</nav>", 1)[0]
    assert re.findall(r'href="([^"]+)"', nav) == ["/", "/octavia/", "/aggregates/", "/usage/", "/instance/", "/address/", "/logs/", "/migrations/"]
    assert re.search(rf'href="{path}"[^>]* aria-current="page"', nav)
    assert re.search(rf'href="{path}" data-loading="[^"]+"', nav)  # loading overlay message
    assert 'src="/static/loading.js"' in html
    assert 'href="/static/osviz.css"' in html
    for asset in re.findall(r'(?:href|src)="(/[^"]+\.(?:css|js))"', html):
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
    assert client is not None and len(backends) == 7
    # Every tool backend holds the same client (one set of credentials, one connection).
    held = {id(cell.cell_contents.client) for fn in backends for cell in fn.__closure__
            if hasattr(cell.cell_contents, "client")}
    assert held == {id(client)}


def test_registry_entries_are_complete():
    for tool in tools.load():
        assert tool.slug and tool.title and tool.nav and tool.description and tool.needs
        assert callable(tool.make_backend) and callable(tool.make_mock) and callable(tool.blueprint)
