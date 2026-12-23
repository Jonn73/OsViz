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

"""The registry of tools mounted under the portal.

A tool is a package exposing ``TOOL = Tool(...)``. To add one:

1. create the package with a ``blueprint(backend)`` factory, a backend class
   (subclass :class:`osviz.client.Backend`) and a demo ``MockBackend``,
2. add its module name to :data:`TOOL_MODULES`.

It is then served at ``/<slug>/`` and listed on the portal page. nginx needs
no change because it proxies the whole site to the one gunicorn service.
"""

import dataclasses
import importlib
from typing import Callable

# Order is the order on the portal page and in the navigation bar.
TOOL_MODULES = ("octavia_viz", "aggregate_viz", "flavor_viz", "usage_viz", "resource_viz", "instance_viz", "address_viz",
                "baremetal_viz", "logs_viz", "migration_viz", "network_viz")


@dataclasses.dataclass(frozen=True)
class Tool:
    slug: str          # URL prefix and blueprint name: /<slug>/
    title: str         # card heading on the portal
    nav: str           # short label in the navigation bar
    description: str   # one or two sentences on the portal card
    needs: str         # the OpenStack permissions it relies on, shown on the portal
    make_backend: Callable  # (client: OpenStackClient) -> backend
    make_mock: Callable     # () -> demo backend
    blueprint: Callable     # (backend) -> flask.Blueprint
    loading: str = "Loading…"  # loading-overlay message when opening the tool


def load(names=None):
    """Import the tools named in ``names`` (default: all), in registry order."""
    wanted = TOOL_MODULES if names is None else [n for n in TOOL_MODULES if n in names]
    return [importlib.import_module(name).TOOL for name in wanted]
