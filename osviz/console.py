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

"""Instance console: the console log, and a link to the interactive VNC console.

Not a tool (no portal card or nav entry): every tool's instance IDs get a
console icon (``templates/osviz/_console.html``) linking to
``/console/<instance id>``, which opens in a popup window. That page shows
what ``openstack console log show <id>`` prints (the last ``?lines=`` lines)
and links to ``/console/<id>/vnc``, which asks Nova for a fresh noVNC URL
(``openstack console url show <id>``) and redirects to it. The URL carries a
short-lived token, so it is only made when the link is clicked.

Uses the suite's shared OpenStack connection. Viewing the log and opening the
console are allowed by Nova's default policy for admins and the instance's
project members, and the VNC console is interactive: anyone who can reach the
site can type into every instance's console with the suite's credential.
"""

import logging
import time
from urllib.parse import urlsplit

from flask import Blueprint, redirect, render_template, request

from .client import Backend
from .display import cli

log = logging.getLogger(__name__)

LINES = (100, 500, 2000, 0)  # choices for ?lines= (0 = the whole log)
DEFAULT_LINES = 500


class NotFound(Exception):
    """No instance with that ID (or not visible to the credential)."""


class ConsoleBackend(Backend):
    def _server(self, server_id):
        from openstack import exceptions

        try:
            server = self.conn.compute.get_server(server_id)
        except exceptions.NotFoundException as exc:
            raise NotFound(server_id) from exc
        return {"id": server.id, "name": server.name, "status": server.status}

    def log(self, server_id, lines):
        """``(server, output)``; ``lines`` 0 or None for the whole log."""
        with self.timed(f"console log of {server_id}", lambda: ""):
            server = self._server(server_id)
            output = self.conn.compute.get_server_console_output(server_id, length=lines or None)
        return server, (output or {}).get("output") or ""

    def vnc_url(self, server_id):
        """A new noVNC console URL for the instance."""
        with self.timed(f"VNC console of {server_id}", lambda: ""):
            self._server(server_id)
            console = self.conn.compute.create_console(server_id, console_type="novnc") or {}
        return console.get("url")


class MockConsoleBackend:
    """Demo console: a boot log for any instance ID; VNC goes to a page explaining it is demo data."""

    def reset(self):
        pass

    def log(self, server_id, lines):
        from . import mock_delay

        time.sleep(mock_delay())
        if server_id.startswith("00000000"):
            raise NotFound(server_id)
        text = "\n".join([
            "[    0.000000] Linux version 6.8.0-45-generic (buildd@lcy02-amd64-075) #45-Ubuntu SMP",
            "[    0.000000] Command line: BOOT_IMAGE=/vmlinuz root=LABEL=cloudimg-rootfs ro console=tty1 console=ttyS0",
            *(f"[    {n / 10:8.6f}] demo boot message {n}" for n in range(1, 60)),
            "[  OK  ] Started cloud-init.service - Cloud-init: Network Stage.",
            "ci-info: ++++++++++++++++++++++++Net device info+++++++++++++++++++++++++",
            "ci-info: | Device |  Up  |   Address   |      Mask     | Scope  |",
            "ci-info: |  ens3  | True |  10.10.0.15 | 255.255.255.0 | global |",
            "<b>not markup</b> & escaped",
            "",
            "Ubuntu 24.04.1 LTS demo ttyS0",
            "",
            "demo login: ",
        ])
        kept = text.splitlines()[-lines:] if lines else text.splitlines()
        return {"id": server_id, "name": "demo-instance", "status": "ACTIVE"}, "\n".join(kept)

    def vnc_url(self, server_id):
        if server_id.startswith("00000000"):
            raise NotFound(server_id)
        return None  # demo: the route shows a page instead of redirecting


def parse_lines(value):
    try:
        lines = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LINES
    return lines if lines in LINES else DEFAULT_LINES


def blueprint(backend):
    bp = Blueprint("console", __name__)

    def failed(server_id, exc, what):
        if isinstance(exc, NotFound):
            return render_template("osviz/console.html", server={"id": server_id}, error=(
                f"No instance {server_id} (or the credential can't see it)."), lines=None, output=None,
                commands=[]), 404
        log.exception("%s of %s failed", what, server_id)
        backend.reset()
        return render_template("osviz/console.html", server={"id": server_id}, error=f"{what} failed: {exc}",
                               lines=None, output=None, commands=[]), 502

    @bp.get("/<uuid:server_id>")
    def show(server_id):
        server_id = str(server_id)
        lines = parse_lines(request.args.get("lines"))
        try:
            server, output = backend.log(server_id, lines)
        except Exception as exc:  # noqa: BLE001 - surface any SDK/auth/policy failure
            return failed(server_id, exc, "Reading the console log")
        commands = [cli("console", "log", "show", *(("--lines", str(lines)) if lines else ()), server_id),
                    cli("console", "url", "show", server_id)]
        return render_template("osviz/console.html", server=server, output=output, lines=lines, choices=LINES,
                               commands=commands, error=None)

    @bp.get("/<uuid:server_id>/vnc")
    def vnc(server_id):
        server_id = str(server_id)
        try:
            url = backend.vnc_url(server_id)
        except Exception as exc:  # noqa: BLE001
            return failed(server_id, exc, "Opening the VNC console")
        if url is None and isinstance(backend, MockConsoleBackend):
            return render_template("osviz/console.html", server={"id": server_id}, output=None, lines=None,
                                   commands=[], error=None, demo_vnc=True)
        if not url or urlsplit(url).scheme not in ("http", "https"):
            return failed(server_id, RuntimeError(f"Nova returned no usable console URL ({url!r})"),
                          "Opening the VNC console")
        return redirect(url)

    return bp
