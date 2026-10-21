# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Flask app (served by gunicorn behind nginx) that takes an IP address or DNS name, finds the OpenStack
Octavia load balancer that owns it, and renders a diagram of the load balancer, listeners, L7 policies,
pools, health monitors and members, with expandable detail sections on every card. The README covers
deployment (nginx, systemd, `clouds.yaml`) and troubleshooting.

## Commands

```bash
. venv/bin/activate                     # project venv (Python 3.12); pytest is not in requirements.txt
pip install -r requirements.txt pytest

pytest                                   # full suite
pytest tests/test_app.py::test_viewmodel_edges   # single test

OCTAVIA_VIZ_MOCK=1 flask --app wsgi run  # demo data, no cloud needed → /?q=203.0.113.25
OS_CLOUD=mycloud flask --app wsgi run    # real cloud via openstacksdk
OCTAVIA_VIZ_MOCK=1 gunicorn -b 127.0.0.1:8000 wsgi:app
```

There is no linter or build step configured.

## Architecture

The request flow is `resolve → backend → viewmodel → template + JS`, and each layer only exchanges
plain dicts:

- `octavia_viz/__init__.py`: `create_app(backend=None)` picks the backend from env
  (`OCTAVIA_VIZ_MOCK`, `OCTAVIA_VIZ_CLOUD`, `OCTAVIA_VIZ_REGION`, `OCTAVIA_VIZ_DEBUG`). The module-level
  `lookup()` turns errors into HTTP statuses (400 invalid input, 404 unresolvable or no LB, 502 OpenStack
  failure, which also calls `backend.reset()` to force re-auth). `/` renders HTML and `/api/lookup`
  returns the same result as JSON.
- `resolve.py`: validates the input and resolves DNS to a list of unique addresses.
- `backend.py`: `OpenStackBackend` holds a lazily created, lock-guarded `openstack.connect()`
  connection. `find()` matches on `vip_address` first and falls back to Neutron floating IP →
  `vip_port_id`. `topology()` fetches the whole tree. Statistics, floating IPs and amphorae go through
  `optional()`, so permission failures become `warnings` instead of errors. `to_plain()` uses
  `to_dict(computed=False, original_names=True)`, so **all dict keys are Octavia API names**
  (`healthmonitor_id`, `l7policies`, `admin_state_up`), not SDK attribute names. Child objects are
  nested in: `listener["l7policies"][i]["rules"]`, `pool["healthmonitor"]`, `pool["members"]`,
  `listener["stats"]`, and `member["backend"]` (`{ports, instances, note, error}` from
  `member_backend()`). That method finds the Neutron port by `fixed_ips` (address, plus `subnet_id` if
  set) and then the Nova server for `compute:*` or `baremetal:*` owners. Servers are cached per lookup,
  and `SERVER_HIDDEN` strips `user_data` and `adminPass`. Per-member failures use `warn_once()`, so a
  403 shows as one warning, not one per member.
- `mock.py`: `MockBackend` returns a static topology with the same shape. **Keep it in sync whenever
  the backend's output shape changes**, because tests and demo mode depend on it.
- `viewmodel.py`: `build(topology)` produces cards (`node()`), the lb and listener nodes, one `groups`
  entry per pool (pool, health monitor, members) and an `edges` list. Edge kinds are `listener`,
  `default`, `l7`, `direct` (pool not used by any listener), `monitor` and `member`. Pools are ordered
  by first reference so listeners sit roughly above their pools. Card DOM ids are
  `{kind}-{resource id}`, and section ids are `{dom_id}--{section id}`. These double as deep-link
  anchors (`#pool-<id>--details`). Nodes can also carry external `links` (the Horizon instance link,
  from `OCTAVIA_VIZ_HORIZON_URL` → `build(topology, horizon_url)`).
- `templates/_node.html` (`card` macro) renders every card, its section links (`.toggle`), and its
  sections, which are always hidden in the card (`.node .section { display: none }`). The single
  `#detail-panel` in `index.html` shows a copy of the chosen section, with a tab per section of that
  card. `index.html` lays out
  the diagram top to bottom in four `.tier`s: lb, listeners, pools (all on one row) and members. The
  members tier holds one `.pool-children` cluster per pool (`id = groups[i].children_id`), hidden
  until selected. Pool nodes carry `expand` (the "Members (n)" expander) and `member_dots`. The edges
  are embedded as JSON in `<script class="edge-data">`. A `<head>` script adds `html.js`, and the CSS
  hides unopened `.pool-children` only under `.js`, so the page still works without JavaScript.
- `static/diagram.js` draws SVG bezier connectors from the bottom-centre of the parent card to the
  top-centre of the child, skipping edges whose ends are hidden (`getClientRects()` is empty). `fanOut()`
  spreads the end points when several lines meet one card. `setChildren()` opens and closes a pool's
  members, either from the expander or a click anywhere on the pool card. `openPanel()` and
  `closePanel()` drive the floating panel: they clone the hidden section and the card's badges,
  build the tabs, mark the card `.active`, and keep `location.hash` in sync via `replaceState`. The
  panel can be dragged by its header and resized with CSS `resize`, and closes with Esc. The JS
  redraws lines on resize via `ResizeObserver`, and handles hover highlighting and hash deep links. Tiers are `pointer-events: none`, with cards re-enabled, so line tooltips work
  behind the transparent tier areas. CSS classes `st-{ok,warn,bad,pending,info,off}` come from `viewmodel.status_class()`.
  Provisioning `ERROR` or `PENDING_*` takes precedence over operating status.
- `apilog.py`: when `OCTAVIA_VIZ_DEBUG` is set, wraps `send()` on the `requests.Session` under the SDK's
  keystoneauth session (`conn.config.get_session().session`). This logs every HTTP call, including
  auth and failed connections, plus a per-lookup summary. `http` mode also enables keystoneauth wire
  logging.
- `backend.config_problem()`: openstacksdk silently falls back to env-var auth, failing later with
  "Auth plugin requires parameters which were not given: auth_url", when `OS_CLOUD` is unset, the cloud
  isn't found, or `clouds.yaml` is unreadable. This function detects those cases up front and reports
  the process's groups.

## Gotchas

- In `deploy/octavia-viz.service`, `Group=www-data` is there so nginx can use the gunicorn socket, but
  it drops the user's own primary group. `SupplementaryGroups=octavia-viz` is required to read
  `/etc/octavia-viz/clouds.yaml` (root:octavia-viz, 0640). `ProtectHome=true` hides home-directory
  `clouds.yaml` files.
- `wsgi.py` applies `ProxyFix` (including `X-Forwarded-Prefix`) so `url_for` works under an nginx
  sub-path. Templates must use `url_for` for links and static files.
- The tests for `apilog` and `config_problem` use a real keystoneauth session and the openstacksdk
  config loader (`importorskip`). Other tests run against `MockBackend` and need only Flask.
