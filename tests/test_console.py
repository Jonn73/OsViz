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

"""The instance console (/console/<id>) and the console icons next to instance IDs."""

import re
from types import SimpleNamespace as NS

import pytest

from osviz import create_app
from osviz.console import ConsoleBackend, MockConsoleBackend, NotFound, parse_lines
from address_viz.mock import MockBackend as AddressMock

from .conftest import FakeClient

WEB01 = "a1b2c3d4-1111-4aaa-8bbb-000000000001"


@pytest.fixture
def client():
    return create_app(mock=True).test_client()


def test_console_page_shows_the_log_and_links_to_vnc(client):
    r = client.get(f"/console/{WEB01}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Console of demo-instance" in html
    assert "&lt;b&gt;not markup&lt;/b&gt; &amp; escaped" in html  # the log is text, never markup
    assert f'href="/console/{WEB01}/vnc" target="_blank"' in html
    assert f"<code>openstack console log show --lines 500 {WEB01}</code>" in html
    assert f"<code>openstack console url show {WEB01}</code>" in html
    assert f'data-copy="{WEB01}"' in html and '<option value="500" selected>' in html

    whole = client.get(f"/console/{WEB01}?lines=0").get_data(as_text=True)
    assert f"<code>openstack console log show {WEB01}</code>" in whole and "Linux version" in whole
    short = client.get(f"/console/{WEB01}?lines=100").get_data(as_text=True)
    assert '<option value="100" selected>' in short and "openstack console log show --lines 100 " in short
    _, tail = MockConsoleBackend().log(WEB01, 3)
    assert tail == "Ubuntu 24.04.1 LTS demo ttyS0\n\ndemo login: "


def test_console_errors(client):
    r = client.get("/console/00000000-0000-4000-8000-000000000000")
    assert r.status_code == 404 and "No instance" in r.get_data(as_text=True)
    assert client.get("/console/not-a-uuid").status_code == 404
    assert client.get("/console/00000000-0000-4000-8000-000000000000/vnc").status_code == 404

    class Broken(MockConsoleBackend):
        resets = 0

        def log(self, server_id, lines):
            raise RuntimeError("nova is down")

        def vnc_url(self, server_id):
            raise RuntimeError("no console proxy")

        def reset(self):
            Broken.resets += 1

    c = create_app(mock=True, console=Broken()).test_client()
    r = c.get(f"/console/{WEB01}")
    assert r.status_code == 502 and "nova is down" in r.get_data(as_text=True) and Broken.resets == 1
    r = c.get(f"/console/{WEB01}/vnc")
    assert r.status_code == 502 and "no console proxy" in r.get_data(as_text=True)


def test_parse_lines():
    assert parse_lines("100") == 100 and parse_lines("0") == 0
    assert parse_lines("7") == 500 and parse_lines("x") == 500 and parse_lines(None) == 500


def test_vnc_redirects_to_a_new_console_url(client):
    demo = client.get(f"/console/{WEB01}/vnc")
    assert demo.status_code == 200 and "Demo data: there is no real VNC console" in demo.get_data(as_text=True)

    class Real(MockConsoleBackend):
        url = "https://novnc.example.com:6080/vnc_auto.html?path=%3Ftoken%3Dabc"

        def vnc_url(self, server_id):
            return self.url

    c = create_app(mock=True, console=Real()).test_client()
    r = c.get(f"/console/{WEB01}/vnc")
    assert r.status_code == 302 and r.headers["Location"] == Real.url
    Real.url = "javascript:alert(1)"
    assert c.get(f"/console/{WEB01}/vnc").status_code == 502


def test_console_icons_next_to_instance_ids(client):
    html = client.get("/address/?q=10.20.0.8").get_data(as_text=True)
    icons = re.findall(r'<a class="console-link" href="/console/([0-9a-f-]+)"\s+target="osviz-console" data-console', html)
    assert len(icons) == 2 and WEB01 not in icons
    assert re.search(r'src="/static/console\.js\?v=\d+"', html)
    assert client.get("/static/console.js").status_code == 200
    page = client.get("/instance/?q=web-01").get_data(as_text=True)
    assert page.count(f'href="/console/{WEB01}"') == 2  # the header and the instance popup's id row
    octavia = client.get("/octavia/?q=203.0.113.25").get_data(as_text=True)
    assert 'class="console-link"' in octavia


def test_no_console_without_a_backend():
    """Every tool's backend injected and no demo mode: no client, so no console route or icons."""
    c = create_app(backends={"address": AddressMock()}, tools=["address"], mock=False).test_client()
    html = c.get("/address/?q=10.20.0.8").get_data(as_text=True)
    assert "console-link" not in html and "console.js" not in html
    assert c.get(f"/console/{WEB01}").status_code == 404


def test_backend_calls():
    pytest.importorskip("openstack")
    from openstack import exceptions

    calls = []

    def get_server(server_id):
        if server_id == "gone":
            raise exceptions.NotFoundException("404")
        return NS(id=server_id, name="web-01", status="ACTIVE")

    def output(server_id, length=None):
        calls.append(("output", server_id, length))
        return {"output": "login: "}

    def create_console(server_id, console_type):
        calls.append(("console", server_id, console_type))
        return {"type": "novnc", "url": "https://novnc.example.com/?token=t"}

    conn = NS(compute=NS(get_server=get_server, get_server_console_output=output, create_console=create_console))
    backend = ConsoleBackend(FakeClient(conn))
    server, text = backend.log("s1", 0)
    assert server == {"id": "s1", "name": "web-01", "status": "ACTIVE"} and text == "login: "
    backend.log("s1", 100)
    assert backend.vnc_url("s1") == "https://novnc.example.com/?token=t"
    assert calls == [("output", "s1", None), ("output", "s1", 100), ("console", "s1", "novnc")]
    with pytest.raises(NotFound):
        backend.log("gone", 100)
