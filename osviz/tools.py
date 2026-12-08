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
TOOL_MODULES = ("octavia_viz", "aggregate_viz", "flavor_viz", "usage_viz", "resource_viz", "instance_viz", "address_viz", "logs_viz", "migration_viz",
                "network_viz")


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
