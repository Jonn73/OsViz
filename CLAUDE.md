# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**OpenStack Visualiser**: one Flask app (one gunicorn service behind nginx, one set of OpenStack
credentials) with a portal at `/` and one tool per sub-path:

- `/octavia/` (`octavia_viz`): look up an Octavia load balancer by IP/DNS and draw its topology.
- `/aggregates/` (`aggregate_viz`): Nova host aggregates and their hypervisors, plus an `unassigned`
  group.

The README covers deployment (nginx, systemd, `clouds.yaml`), upgrading from release 1/2, adding a
tool, and troubleshooting.

## Commands

```bash
. venv/bin/activate                     # project venv (Python 3.12); pytest is not in requirements.txt
pip install -r requirements.txt pytest

pytest                                   # full suite
pytest tests/test_app.py::test_viewmodel_edges   # single test

OSVIZ_MOCK=1 flask --app wsgi run        # demo data in every tool → / and /octavia/?q=203.0.113.25
OS_CLOUD=mycloud flask --app wsgi run    # real cloud via openstacksdk
OSVIZ_MOCK=1 gunicorn -b 127.0.0.1:8000 wsgi:app
```

There is no linter or build step configured.

## Architecture

### Suite (`osviz/`)

- `__init__.create_app(backends=None, mock=None, tools=None)` builds the app. It creates **one**
  `OpenStackClient` (unless every tool is mocked or injected), builds each tool's backend from it, and
  registers each tool's blueprint at `/<slug>`. It also serves the portal (`/`, which redirects legacy
  `/?q=` links to `/octavia/`) and `/healthz`. A context processor gives every template
  `osviz_tools`, `osviz_cloud`, `osviz_region` and `osviz_mock`. Tests inject backends with
  `create_app(backends={"octavia": MockBackend()}, tools=["octavia"])`.
- `tools.py`: `TOOL_MODULES` (registry order = portal and nav order) and the `Tool` record (slug,
  title, nav, description, needs, `make_backend(client)`, `make_mock()`, `blueprint(backend)`). Each
  tool package exposes `TOOL`. `OSVIZ_TOOLS` filters by slug.
- `client.py`: `OpenStackClient` is the lazy, lock-guarded `openstack.connect()`. It runs
  `config_problem()` at init (logged) and before connecting (raises `ConfigError`), and provides
  `reset()`, `timed(subject, summarise)` for the debug summary line, `problem()` and `describe()`. Tool
  backends subclass `Backend`, which exposes `self.conn` and `reset()`/`timed()` on the shared client.
  `to_plain()` converts SDK resources with `to_dict(computed=False, original_names=True)`, so **all
  dict keys are OpenStack API names** (`healthmonitor_id`, `l7policies`, `admin_state_up`), not SDK
  attribute names.
- `config_problem()`: openstacksdk silently falls back to env-var auth, failing later with "Auth plugin
  requires parameters which were not given: auth_url", when `OS_CLOUD` is unset, the cloud isn't
  found, or `clouds.yaml` is unreadable. This function detects those cases up front and reports the
  process's groups.
- `apilog.py`: when `OSVIZ_DEBUG` is set, wraps `send()` on the `requests.Session` under the SDK's
  keystoneauth session (`conn.config.get_session().session`). This logs every HTTP call (logger
  `osviz.api`), including auth and failed connections, plus a per-lookup summary. `http` mode also
  enables keystoneauth wire logging.
- `display.py`: `fmt()` and `rows()` for key/value tables.
- `templates/osviz/_nav.html` is included at the top of every page. `static/osviz.css` holds the
  colour tokens (light/dark), base page, nav and portal styles. Tool CSS only adds tool-specific rules.

Each tool's blueprint uses its own `templates/<slug>/` folder (template names are global across
blueprints) and its own static files at `/<slug>/static/`. Templates must use `url_for` for links,
e.g. `url_for('octavia.index')`, `url_for('octavia.static', ...)` and `url_for('static', ...)` for
suite assets. `wsgi.py` applies `ProxyFix` with `X-Forwarded-Prefix`, so the suite also works under a
sub-path.

### Aggregates tool (`aggregate_viz/`)

- `backend.AggregateBackend.inventory()` makes 3 Nova calls. Hypervisors are requested with
  `microversion=min(cloud max, 2.87)` (the SDK forwards `microversion` through `hypervisors(**query)`),
  because Nova 2.88 removed the vcpus, memory, disk and running_vms fields. `with_servers` is only
  sent at 2.53 or later.
- `viewmodel.build()` matches aggregate `hosts` (compute service hosts) to `hypervisor.service.host`.
  A host can be in several aggregates, and its row ids are scoped per group (`agg-<id>--hv-<id>`).
  Hypervisors in no aggregate go into the synthetic last group `agg-unassigned`. Aggregate hosts with
  no hypervisor become `missing_hosts`.
- `static/aggregates.js`: single-selection cards, expandable rows, filter, and hash sync. Under
  `html.js`, CSS hides unselected `.agg-detail` and closed `.hv-details`.

### Octavia tool (`octavia_viz/`)

The request flow is `resolve → backend → viewmodel → template + JS`, and each layer only exchanges
plain dicts:

- `octavia_viz/__init__.py`: `lookup()` turns errors into HTTP statuses (400 invalid input, 404
  unresolvable or no LB, 502 OpenStack failure, which also calls `backend.reset()` to force re-auth).
  The blueprint serves `/octavia/` (HTML) and `/octavia/api/lookup` (JSON).
- `resolve.py`: validates the input and resolves DNS to a list of unique addresses.
- `backend.py`: `OpenStackBackend.find()` matches on `vip_address` first and falls back to Neutron
  floating IP → `vip_port_id`. `topology()` fetches the whole tree. Statistics, floating IPs and
  amphorae go through `optional()`, so permission failures become `warnings` instead of errors. Child
  objects are nested in: `listener["l7policies"][i]["rules"]`, `pool["healthmonitor"]`,
  `pool["members"]`, `listener["stats"]`, and `member["backend"]` (`{ports, instances, note, error}`
  from `member_backend()`). That method finds the Neutron port by `fixed_ips` (address, plus
  `subnet_id` if set) and then the Nova server for `compute:*` or `baremetal:*` owners. Servers are
  cached per lookup, and `SERVER_HIDDEN` strips `user_data` and `adminPass`. Per-member failures use
  `warn_once()`, so a 403 shows as one warning, not one per member.
- `viewmodel.py`: `build(topology, horizon_url)` produces cards (`node()`), the lb and listener nodes,
  one `groups` entry per pool (pool, health monitor, members) and an `edges` list. Edge kinds are
  `listener`, `default`, `l7`, `direct` (pool not used by any listener), `monitor` and `member`. Pools
  are ordered by first reference so listeners sit roughly above their pools. Card DOM ids are
  `{kind}-{resource id}`, and section ids are `{dom_id}--{section id}`. These double as deep-link
  anchors (`#pool-<id>--details`). Nodes can also carry external `links` (the Horizon instance link,
  from `OSVIZ_HORIZON_URL`).
- `templates/octavia/_node.html` (`card` macro) renders every card, its section links (`.toggle`), and
  its sections, which are always hidden in the card (`.node .section { display: none }`). The single
  `#detail-panel` in `octavia/index.html` shows a copy of the chosen section, with a tab per section of
  that card. `index.html` lays out the diagram top to bottom in four `.tier`s: lb, listeners, pools
  (all on one row) and members. The members tier holds one `.pool-children` cluster per pool
  (`id = groups[i].children_id`), hidden until selected. Pool nodes carry `expand` (the "Members (n)"
  expander) and `member_dots`. The edges are embedded as JSON in `<script class="edge-data">`. A
  `<head>` script adds `html.js`, and the CSS hides unopened `.pool-children` only under `.js`, so the
  page still works without JavaScript.
- `static/diagram.js` draws SVG bezier connectors from the bottom-centre of the parent card to the
  top-centre of the child, skipping edges whose ends are hidden (`getClientRects()` is empty).
  `fanOut()` spreads the end points when several lines meet one card. `setChildren()` opens and closes
  a pool's members, either from the expander or a click anywhere on the pool card. `openPanel()` and
  `closePanel()` drive the floating panel: they clone the hidden section and the card's badges, build
  the tabs, mark the card `.active`, and keep `location.hash` in sync via `replaceState`. The panel
  can be dragged by its header and resized with CSS `resize`, and closes with Esc. The JS redraws
  lines on resize via `ResizeObserver`. Tiers are `pointer-events: none`, with cards re-enabled, so
  line tooltips work behind the transparent tier areas. CSS classes
  `st-{ok,warn,bad,pending,info,off}` come from `viewmodel.status_class()`. Provisioning `ERROR` or
  `PENDING_*` takes precedence over operating status.

Each tool's `mock.py` `MockBackend` returns static data with the same shape as its backend. **Keep it
in sync whenever a backend's output shape changes**, because tests and demo mode depend on it.

## Gotchas

- The single credential must satisfy the most demanding enabled tool. The aggregates tool needs Nova
  admin, so the Octavia tool also sees every project.
- In `deploy/osviz.service`, `Group=www-data` is there so nginx can use the gunicorn socket, but it
  drops the user's own primary group. `SupplementaryGroups=osviz` is required to read
  `/etc/osviz/clouds.yaml` (root:osviz, 0640). `ProtectHome=true` hides home-directory `clouds.yaml`
  files.
- nginx proxies everything, static files included, so adding a tool needs no nginx change. Don't add
  per-tool nginx locations.
- Tests: `tests/conftest.py` has `FakeClient(conn)` for constructing backends against a fake SDK
  connection. The tests for `apilog` and `config_problem` use a real keystoneauth session and the
  openstacksdk config loader (`importorskip`). Other tests run against `MockBackend` and need only
  Flask.
