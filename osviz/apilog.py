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

"""Debug logging of every HTTP request the OpenStack SDK makes.

Enabled for the whole suite with ``OSVIZ_DEBUG``:

``1`` (or ``true``/``yes``/``api``)
    One line per request (method, URL, status, duration and request ID),
    the cloud being connected to, and a summary after each lookup.
``http``
    The above, plus keystoneauth/openstacksdk wire logging with full request
    and response headers and bodies. Tokens are logged as SHA256 hashes and
    authentication requests are never logged, but response bodies are, so
    use this only while troubleshooting.

Requests are logged by wrapping ``send()`` on the ``requests`` session under
the SDK's keystoneauth session. That covers authentication, version
discovery and API calls, and also logs failed connections.
"""

import logging
import threading
import time
from urllib.parse import urlsplit

log = logging.getLogger("osviz.api")

OFF, API, HTTP = None, "api", "http"
_REQUEST_ID_HEADERS = ("x-openstack-request-id", "x-compute-request-id", "openstack-request-id")

_tally = threading.local()


def parse_mode(value):
    value = (value or "").strip().lower()
    if value in ("", "0", "false", "no", "off"):
        return OFF
    if value == HTTP:
        return HTTP
    return API


def configure(mode):
    """Raise the log levels that ``mode`` needs. Safe to call more than once."""
    if mode is OFF:
        return
    log.setLevel(logging.DEBUG)
    if mode == HTTP:
        for name in ("keystoneauth", "openstack"):
            logging.getLogger(name).setLevel(logging.DEBUG)


def _service(url):
    """Short endpoint label for a URL, e.g. ``keystone.example.com:5000``."""
    parts = urlsplit(url)
    return parts.netloc or url


def _request_id(response):
    for header in _REQUEST_ID_HEADERS:
        value = response.headers.get(header)
        if value:
            return value
    return "-"


def instrument(conn):
    """Log every request made through ``conn``'s HTTP session."""
    requests_session = conn.config.get_session().session
    if getattr(requests_session, "_octavia_viz_logged", False):
        return
    original_send = requests_session.send

    def send(request, **kwargs):
        started = time.monotonic()
        try:
            response = original_send(request, **kwargs)
        except Exception as exc:
            elapsed = (time.monotonic() - started) * 1000
            _count(elapsed)
            log.warning("%s %s FAILED after %.0f ms: %s: %s",
                        request.method, request.url, elapsed, type(exc).__name__, exc)
            raise
        elapsed = (time.monotonic() - started) * 1000
        _count(elapsed)
        level = logging.WARNING if response.status_code >= 500 else logging.INFO
        log.log(level, "%s %s -> %s in %.0f ms [%s] (%s)",
                request.method, request.url, response.status_code, elapsed,
                _request_id(response), _service(request.url))
        return response

    requests_session.send = send
    requests_session._octavia_viz_logged = True


def log_connection(conn):
    """Log which cloud, region and identity endpoint ``conn`` uses (no secrets)."""
    config = conn.config
    auth = config.get_session().auth
    log.info("Connecting to cloud %r (region %s, auth %s via %s)",
             config.name,
             config.get_region_name() or "default",
             config.config.get("auth_type") or "password",
             getattr(auth, "auth_url", None) or "unknown auth_url")


def start_lookup():
    _tally.calls, _tally.ms = 0, 0.0
    _tally.started = time.monotonic()


def end_lookup(subject, summary):
    """Log one line for the lookup, e.g. ``Lookup 203.0.113.9: 1 load balancer(s), ...``."""
    if not hasattr(_tally, "started"):
        return
    wall = (time.monotonic() - _tally.started) * 1000
    log.info("Lookup %s: %s, %d API request(s), %.0f ms in API, %.0f ms total",
             subject, summary, _tally.calls, _tally.ms, wall)
    del _tally.started


def _count(elapsed):
    if hasattr(_tally, "started"):
        _tally.calls += 1
        _tally.ms += elapsed
