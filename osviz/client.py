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

"""OpenStack connection handling shared by every visualiser tool.

The app creates one :class:`OpenStackClient` (one set of credentials, one
SDK connection) and hands it to each tool's backend, which subclasses
:class:`Backend` to reach it.
"""

import contextlib
import json
import logging
import os
import threading

from . import apilog

log = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """openstacksdk has no usable cloud configuration."""


def config_problem(cloud=None, cloud_env="OSVIZ_CLOUD"):
    """Explain why openstacksdk cannot find credentials, or return None.

    When no ``clouds.yaml`` entry is selected, openstacksdk silently falls back
    to ``OS_*`` environment variables and fails later with the unhelpful
    "Auth plugin requires parameters which were not given: auth_url". The
    same happens when the selected file is unreadable, because unreadable
    files are skipped without warning. ``cloud_env`` names the application's
    own override variable in the message.
    """
    import grp
    import pwd

    from openstack.config import loader as os_loader

    if os.environ.get("OS_AUTH_URL"):
        return None  # credentials come straight from OS_* variables

    config = os_loader.OpenStackConfig()
    wanted = cloud or os.environ.get("OS_CLOUD")
    # Without a file the loader still reports a placeholder "defaults" cloud.
    names = ([n for n in config.get_cloud_names() if n != config.envvar_key]
             if config.config_filename else [])
    if wanted in names or (not wanted and len(names) == 1):
        return None

    user = pwd.getpwuid(os.geteuid()).pw_name
    groups = []
    for gid in dict.fromkeys([os.getegid(), *os.getgroups()]):
        try:
            groups.append(grp.getgrgid(gid).gr_name)
        except KeyError:
            groups.append(str(gid))
    searched = list(dict.fromkeys(getattr(config, "_config_files", os_loader.CONFIG_FILES)))
    problems = []
    file_env = os.environ.get("OS_CLIENT_CONFIG_FILE")
    if file_env and not os.path.exists(file_env):
        problems.append(f"OS_CLIENT_CONFIG_FILE={file_env} does not exist")
    unreadable = [p for p in searched if os.path.exists(p) and not os.access(p, os.R_OK)]
    if unreadable:
        problems.append(f"{', '.join(unreadable)} is not readable by user {user!r} "
                        f"(groups: {', '.join(groups)})")
    if wanted:
        problems.append(f"cloud {wanted!r} not found")
    else:
        problems.append(f"no cloud selected: set OS_CLOUD (or {cloud_env})")
    if config.config_filename:
        problems.append(f"{config.config_filename} defines: {', '.join(names) or 'no clouds'}")
    else:
        dirs = dict.fromkeys(os.path.dirname(p) or "." for p in searched)
        problems.append(f"no readable clouds.yaml in {', '.join(dirs)}")
    return "OpenStack configuration problem: " + "; ".join(problems)


def to_plain(resource):
    """Convert an SDK resource (or anything) into JSON-safe builtins.

    Keys are the OpenStack API's own names (``original_names=True``), not
    openstacksdk attribute names.
    """
    if resource is None:
        return None
    if hasattr(resource, "to_dict"):
        resource = resource.to_dict(computed=False, original_names=True)
    return json.loads(json.dumps(resource, default=str))


class OpenStackClient:
    """A lazily created, lock-guarded SDK connection shared by all tools.

    The configuration is checked at construction (logged) and again before
    connecting (raised as :class:`ConfigError`), and API logging is attached
    when ``debug`` is set (see :mod:`osviz.apilog`).
    """

    cloud_env = "OSVIZ_CLOUD"  # named in "no cloud selected" messages

    def __init__(self, cloud=None, region=None, debug=None):
        self._cloud = cloud
        self._region = region
        self._debug = debug
        apilog.configure(debug)
        problem = config_problem(cloud, self.cloud_env)
        if problem:
            log.error("%s. Lookups will fail until this is fixed.", problem)
        self._conn = None
        self._lock = threading.Lock()

    @property
    def conn(self):
        with self._lock:
            if self._conn is None:
                import openstack

                problem = config_problem(self._cloud, self.cloud_env)
                if problem:
                    raise ConfigError(problem)
                kwargs = {}
                if self._cloud:
                    kwargs["cloud"] = self._cloud
                if self._region:
                    kwargs["region_name"] = self._region
                self._conn = openstack.connect(**kwargs)
                if self._debug:
                    apilog.instrument(self._conn)
                    apilog.log_connection(self._conn)
            return self._conn

    def reset(self):
        """Drop the connection so the next request re-authenticates."""
        with self._lock:
            self._conn = None

    def problem(self):
        """The current configuration problem, if any (no API call)."""
        return config_problem(self._cloud, self.cloud_env)

    def describe(self):
        """``(cloud name, region)`` as configured, for display (no API call)."""
        return (self._cloud or os.environ.get("OS_CLOUD") or "from OS_* variables",
                self._region or os.environ.get("OS_REGION_NAME"))

    @contextlib.contextmanager
    def timed(self, subject, summarise):
        """Log a per-lookup API summary when debugging.

        ``summarise`` is called with no arguments after the block, and returns
        the result part of the line, e.g. ``"1 load balancer(s)"``.
        """
        if self._debug:
            apilog.start_lookup()
        try:
            yield
        finally:
            if self._debug:
                apilog.end_lookup(subject, summarise())


class Backend:
    """Base for tool backends: reaches the shared :class:`OpenStackClient`."""

    def __init__(self, client):
        self.client = client

    @property
    def conn(self):
        return self.client.conn

    @property
    def shared(self):
        """The cached datasets every tool shares (:class:`osviz.shared.SharedData`)."""
        from .shared import for_client

        return for_client(self.client)

    def reset(self):
        self.client.reset()

    def timed(self, subject, summarise):
        return self.client.timed(subject, summarise)
