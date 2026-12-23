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

import json
import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from osviz import apilog

ks_session = pytest.importorskip("keystoneauth1.session")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True}).encode()
        self.send_response(503 if self.path == "/broken" else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-OpenStack-Request-ID", "req-1234")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def conn():
    session = ks_session.Session()
    return SimpleNamespace(config=SimpleNamespace(get_session=lambda: session)), session


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("value,mode", [("", None), ("0", None), ("off", None),
                                        ("1", "api"), ("yes", "api"), ("HTTP", "http")])
def test_parse_mode(value, mode):
    assert apilog.parse_mode(value) == mode


def test_logs_requests_and_failures(server, conn, caplog):
    fake_conn, session = conn
    apilog.instrument(fake_conn)
    apilog.instrument(fake_conn)  # idempotent: must not double-log
    caplog.set_level(logging.INFO, logger="osviz.api")

    apilog.start_lookup()
    session.get(f"{server}/v2/lbaas/loadbalancers?vip_address=10.0.0.5", authenticated=False)
    session.get(f"{server}/broken", authenticated=False, raise_exc=False)
    with pytest.raises(Exception):
        session.get(f"http://127.0.0.1:{_free_port()}/v3", authenticated=False)
    apilog.end_lookup("10.0.0.5", "0 load balancer(s)")

    msgs = [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "osviz.api"]
    assert len(msgs) == 4, msgs
    assert msgs[0][0] == "INFO"
    assert "GET " in msgs[0][1] and "vip_address=10.0.0.5 -> 200" in msgs[0][1] and "[req-1234]" in msgs[0][1]
    assert msgs[1][0] == "WARNING" and "-> 503" in msgs[1][1]
    assert msgs[2][0] == "WARNING" and "FAILED" in msgs[2][1]
    assert "3 API request(s)" in msgs[3][1]


def test_backend_without_debug_does_not_instrument():
    from octavia_viz.backend import OpenStackBackend

    from .conftest import FakeClient

    conn = SimpleNamespace(load_balancer=SimpleNamespace(load_balancers=lambda **q: []),
                           network=SimpleNamespace(ips=lambda **q: []))
    b = OpenStackBackend(FakeClient(conn))
    assert b.lookup(["10.0.0.5"]) == []
