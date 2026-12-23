# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**OpenStack Visualiser**: one Flask app (one gunicorn service behind nginx, one set of OpenStack
credentials) with a portal at `/` and one tool per sub-path:

- `/octavia/` (`octavia_viz`): look up an Octavia load balancer by IP/DNS and draw its topology.
- `/aggregates/` (`aggregate_viz`): Nova host aggregates and their hypervisors, plus an `unassigned`
  group, with each hypervisor's kernel version over SNMP when a community is configured.
- `/flavors/` (`flavor_viz`, "Flavours"): flavours grouped by type (`<type>.<size>` names; others under
  "Special cases"), sizes compared by vCPUs/RAM/disk, and a popup of the hypervisors each flavour's
  `aggregate_instance_extra_specs` allow.
- `/usage/` (`usage_viz`): instances and vCPUs per hypervisor by aggregate, oversubscription against
  Placement, every hypervisor with its aggregates and kernel version (filterable, with the history when
  it changed), instances by flavor, and instances not on any hypervisor.
- `/resources/` (`resource_viz`, "Resource Inventory"): the Placement inventory and usage of every
  hypervisor (root resource provider, with nested providers inside) as a grid sorted by name, with a
  name filter.
- `/instance/` (`instance_viz`): look up an instance by ID or name (a list to choose from when the name
  is shared) and draw its ports, networks/subnets, routers, security groups, volumes and hypervisor, with
  the L3/DHCP agent nodes.
- `/address/` (`address_viz`, "Instance Search"): map an IP address or host name, or a regular expression
  on instance names, to instance(s) (ID linked to the instance tool, name, owner, project), listing every
  match.
- `/baremetal/` (`baremetal_viz`, "Bare Metal"): every Ironic node, and a card per node (`/baremetal/node/<id>`):
  the real hardware from the inspection inventory, its BMC derived from `driver_info` with a link to the BMC's
  web interface and `ipmitool`/Redfish commands, state, instance, ports with switch cabling, firmware, BIOS.
  Instances on bare metal link there from every tool.
- `/migrations/` (`migration_viz`): Nova migrations of the last 24 hours with source/destination
  hypervisor and status (running green, queued yellow, failed red), refreshing every 30 seconds.
- `/networks/` (`network_viz`, "Provider Network Commands"): writes (never runs) the `openstack` commands
  that create a VLAN provider network, its subnet and `access_as_shared` RBAC policies for chosen projects,
  with defaults from the suite's settings file.
- `/console/<instance id>` (`osviz/console.py`, shared by every tool): an instance's console log in a
  popup window, linked from a console icon beside every instance ID, with a link to its VNC console.
- `/logs/` (`logs_viz`): search OpenSearch logs (Kolla's `flog-*` by default) by hypervisor or control node
  (autocompleted from OpenStack), program (a list), regular expression and time range (default the last
  24 hours), with `opensearch-py` and settings from a file.

The README is user documentation for the current version only: creating the OpenStack application
credential and the roles each tool needs, installing with `deploy/install.sh`, configuration, the tools,
debugging and troubleshooting. Keep it free of version history.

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

Configuration is all environment variables, documented in the module docstrings of
`osviz/__init__.py` (suite-wide: `OSVIZ_CLOUD` overrides `OS_CLOUD`, `OSVIZ_REGION`, `OSVIZ_MOCK`,
`OSVIZ_DEBUG`, `OSVIZ_TOOLS`, `OSVIZ_MOCK_DELAY`, `OSVIZ_HORIZON_URL`, `OSVIZ_SNMP_CONFIG`,
`OSVIZ_STATE_DIR`, `OSVIZ_CONFIG`, `OSVIZ_CACHE_MINUTES` (falls back to the older `OSVIZ_USAGE_CACHE_MINUTES`),
`OSVIZ_CACHE_DIR`) and `usage_viz/__init__.py` and `logs_viz/__init__.py` (`OSVIZ_OPENSEARCH_CONFIG`)
and `address_viz/__init__.py` (`OSVIZ_SEARCH_CACHE_MINUTES`).
Document new variables there and in the README.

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
- Static files are cached by browsers for an hour (`SEND_FILE_MAX_AGE_DEFAULT`), so `static_version()`
  (a `url_defaults` hook) adds `?v=<file mtime>` to every `url_for('static' | '<tool>.static', ...)`. A
  changed JS/CSS file therefore gets a new URL at once. Always link static files with `url_for`.
- `display.py`: `fmt()` and `rows()` for key/value tables. `rows()` adds `copy_text` for identifier
  fields (`copyable()`: `id`, `*_id`, `COPY_FIELDS`; value from `identifier()`, a single token).
  `cli(*args)` gives a shell-quoted `openstack ...` command, or None if an argument is missing.
- Copy-to-clipboard buttons, used in every tool's details panes: `templates/osviz/_copy.html`
  `copy_button(text, what)` and `cli_lines(commands)` (the "OpenStack CLI" block that shows the commands
  printing the same details as a pane, each with a button; `.cli*` in `osviz.css`) (inline SVG icon
  `_copy_icon.html`, `fill="currentColor"`), `static/copy.js` (delegated clicks, clipboard API with an
  `execCommand` fallback outside secure contexts, creates `#copy-status` for screen readers) and the
  `.copy` rules in `osviz.css` (hidden unless `html.js`). Feedback is only the background: buttons whose
  text was copied last keep `.in-clipboard`, a failure flashes `.failed`; never change the button's
  content. Content added later (cloned templates, fetched fragments, refreshed tables) calls
  `window.osvizCopy.refresh(root)`. Every kv macro renders `r.copy_text`; keep it on hand-built rows. Put
  buttons in panes, never inside a clickable card or row (the click would also toggle it).
- Instance console (`console.py`, not a tool: no card or nav entry): blueprint at `/console/`
  registered by `create_app(console=...)` (default `MockConsoleBackend` in demo mode, else
  `ConsoleBackend(client)`; none when there is no client, as when tests inject every tool's backend).
  `/console/<uuid>` renders `templates/osviz/console.html` (the console log via
  `get_server_console_output(length=)`, `?lines=` from `LINES`, the `console log show`/`console url show`
  commands); `/console/<uuid>/vnc` calls `create_console(console_type="novnc")` and redirects to an
  http(s) URL (the mock renders a demo note). `NotFound` → 404, other failures → 502 and `reset()`.
  `templates/osviz/_console.html` `console_link(server_id, name)` (icon `_console_icon.html`, from
  `console.svg`) goes beside every instance ID: rows carry `console_id` (Octavia `instance_summary()`,
  instance tool `_console_row()`) and the kv macros render it. It checks the `osviz_console` **Jinja
  global** (not a context variable, so macros imported without context see it) and renders nothing
  without a console. `static/console.js` (loaded by `_nav.html` only with a console) opens the links in
  one `osviz-console` popup window (delegated, so later content works; `stopPropagation` so a card
  doesn't toggle). The link has `data-no-loading`.
- Bare metal links (`osviz/ironic.py`, `templates/osviz/_baremetal.html`): `node_of(server, hypervisor_type=None)`
  is the Ironic node UUID of an instance on bare metal (Nova's Ironic driver uses the node UUID as
  `OS-EXT-SRV-ATTR:hypervisor_hostname`; a known hypervisor type settles it, else a UUID-shaped host name);
  `node_from_hostname()` for hypervisors. `baremetal_link(node_id, name)` (icon `_baremetal_icon.html`,
  `.baremetal-link` styled with `.console-link` in `osviz.css`) links to `baremetal.node`, rendering nothing
  without a node or when the tool is off (the `osviz_baremetal` **Jinja global**). Rows carry it as
  `baremetal_node` (address search rows and its CSV, instance candidates, resource instances, aggregate
  hypervisor rows) or `baremetal_id` on kv rows (Octavia `instance_summary()`, rendered by the kv macros);
  `usage/_hypervisor.html` uses `hv.name` for Ironic hypervisors.
- `static/loading.js` (loaded by `_nav.html`, so on every page): a `window`-level click/submit listener
  that runs after the page's own handlers and skips anything `defaultPrevented`. It shows a loading
  overlay 250 ms into same-site navigation. The message comes from the nearest `data-loading`
  attribute, and the nav links and portal cards use `Tool.loading`. `data-no-loading` opts out.
  `osviz.mock_delay()` (`OSVIZ_MOCK_DELAY`) slows every demo backend so the loading screens can be
  seen.
- `templates/osviz/_nav.html` is included at the top of every page. `static/osviz.css` holds the
  colour tokens (light/dark), base page, nav and portal styles. Tool CSS only adds tool-specific rules.
  `static/logo.svg` (the OpenStack mark with a magnifying glass; its own `prefers-color-scheme` rules)
  is the nav's home icon and every page's `<link rel="icon">` (right after `<meta charset>`).
- Shared OpenStack data (`shared.py`): `SharedData` caches named *datasets* (`FETCHERS`: `hypervisors`
  = `{microversion, hypervisors}` at `min(cloud max, 2.87)` with `with_servers` from 2.53 (Nova 2.88
  removed vcpus/memory/disk/running_vms), `aggregates`, `services` (nova-compute), `servers` (all
  projects), `projects` (id → name), `flavors` (with extra specs and private `access_project_ids`),
  `placement` (providers with inventories/usages)) as API-name JSON in
  `<cache dir>/shared-<cloud[-region]>-<name>.json`, shared by every tool and worker. `get(name, since)`
  returns a `Dataset` (`value`, `fetched_at`, `warnings`), fetching when stale (`ttl_minutes()`,
  `OSVIZ_CACHE_MINUTES`) or older than `since` (a refresh), under a per-dataset `flock` so one worker
  fetches while the others wait; a failed fetch raises and caches nothing; an unusable directory
  (`cache_problem()`) → per-worker memory with the problem as a warning. `Backend.shared` is the client's
  one store (`for_client()`). The usage collection fills them all; aggregates, flavours and resources
  read them (`inventory(refresh=False)` → `fetched_at` = oldest dataset). Their pages render
  `osviz/_freshness.html` `freshness(view.fetched_at)` ("OpenStack data from N min ago · Refresh", Jinja
  globals `osviz_data_age`/`osviz_refresh_url`); `?refresh=1` fetches afresh and redirects to
  `osviz.without_refresh()`. Mocks take `refresh` and return `fetched_at`. `tests/conftest.py` patches
  `hypervisor_microversion` and `openstack.utils.supports_microversion` (fake connections can't
  negotiate). Bump `shared.VERSION` when a dataset's shape changes.

Licence: GPL-3.0-or-later (`LICENSE`). Every `.py`, `.js`, `.css`, `.html` (as a Jinja `{# -#}` comment) and `.sh`
file starts with the licence notice (after any shebang); give new files the same header.

Adding a tool: create the package (exposing `TOOL`, a `blueprint(backend)` factory, a `Backend`
subclass and a `MockBackend`) and add its module name to `TOOL_MODULES`. The portal, nav,
`install.sh` and nginx pick it up with no other change.

Each tool's blueprint uses its own `templates/<slug>/` folder (template names are global across
blueprints) and its own static files at `/<slug>/static/`. Templates must use `url_for` for links,
e.g. `url_for('octavia.index')`, `url_for('octavia.static', ...)` and `url_for('static', ...)` for
suite assets. `wsgi.py` applies `ProxyFix` with `X-Forwarded-Prefix`, so the suite also works under a
sub-path.

### Aggregates tool (`aggregate_viz/`)

- `backend.AggregateBackend.inventory(refresh)` reads the shared `aggregates`, `hypervisors` and
  `services` datasets (services optional, a warning).
- `viewmodel.build()` matches aggregate `hosts` (compute service hosts) to `hypervisor.service.host`.
  A host can be in several aggregates, and its row ids are scoped per group (`agg-<id>--hv-<id>`).
  Hypervisors in no aggregate go into the synthetic group `agg-unassigned`, which is always sorted
  last and styled grey (`.agg-card.synthetic`, shared `--special` token). Real aggregates are sorted by
  `hypervisor_count` descending, then name. Aggregate hosts with no hypervisor
  become `missing_hosts`. `multi` lists hypervisors whose host is in 2+ aggregates. Each entry links
  to `{dom_id, row_id}` per aggregate, which `aggregates.js` `openAt()` uses to select the card and
  expand that row.
- Groups and hypervisor rows carry `cli` (`aggregate show`; `hypervisor show`, `compute service list
  --host`, `server list --all-projects --host`), rendered by `cli_lines` in the detail panes.
- Kernel versions: `osviz/snmp.py` is a dependency-free SNMPv2c `GET` client (BER by hand;
  `get_many()` asks every host at once from one UDP socket per address family, matching replies by
  request ID and source, retransmitting `retries` times). Settings: `/etc/osviz/snmp.yaml`
  (`OSVIZ_SNMP_CONFIG`, `deploy/snmp.yaml.example`, `install.sh --snmp-config`); a missing file or no
  community (`REPLACE_ME`) = off, an invalid one = a page warning. `KernelProbe.lookup(hypervisors)`
  queries `sysDescr.0` at `Config.address` (`host_ip` by default; Ironic skipped), cached for
  `cache_seconds` (failures `ERROR_CACHE_SECONDS`) in `<cache dir>/snmp-kernels.json`, shared by every
  worker (`flock` while querying; keyed by a hash of community and port, never the community itself;
  memory fallback). `KernelProbe.shared()` is the one probe per process that every tool's backend uses. `AggregateBackend(client, probe=)` puts the
  results in `inventory["kernels"]` (hypervisor id → `{address, sys_descr, kernel, error}`, None when
  off); `viewmodel` sets `kernel`/`snmp` rows, `kernels_known` and `columns` (the table's colspan).
  `tests/conftest.py` points `OSVIZ_SNMP_CONFIG` at a missing file and `OSVIZ_STATE_DIR` at a temp dir.
- Kernel history: `osviz/kernel_history.py` `KernelHistory` is the permanent record,
  `<state dir>/kernel-history.json` (`OSVIZ_STATE_DIR`, `$STATE_DIRECTORY` = systemd `StateDirectory`,
  `/var/lib/osviz`), `{hypervisor_hostname: [{kernel, sys_descr, first_seen, last_seen}]}` oldest first,
  never pruned; `record()` (flock + atomic replace, 0600) extends `last_seen` or appends on a change;
  unusable directory → per-worker memory and `problem()`. `KernelProbe` records only answers it just
  queried (not its cache hits) and adds each hypervisor's `history` to its result; `view()` formats it
  newest first. Changed = more than one entry. The aggregates mock's `KERNEL_HISTORY` is the demo data
  for both tools.
- `static/aggregates.js`: single-selection cards, expandable rows, filter, and hash sync. Under
  `html.js`, CSS hides unselected `.agg-detail` and closed `.hv-details`. It exposes
  `window.osvizAggregates.openAt`.
- `?show=down|disabled` (`viewmodel.SHOW`, `build(inventory, show)`; the topbar's down/disabled counts
  link there): groups keep only matching rows (`shown`), groups without any are dropped, and the map
  and `multi` are filtered; totals (including `multi`) stay global; a `.show-banner` links back.
- Topbar: `.multi-button` (jumps to `#multi`), **Visualise** (`[data-open-map]`, shown by JS) and
  **Refresh** (`?refresh=1`). `viewmodel.build()["map"]` (`{aggregates: [{id = group dom_id, name,
  synthetic, count}] (non-empty only), hypervisors: [{id, name, state, status, status_class, vms,
  groups, rows: {group dom_id: row dom_id}}]}`) is embedded as `#agg-map-data` JSON for
  `static/aggregates-map.js`: `<dialog id="agg-map">` with an SVG Euler diagram. Its layout (pure
  `compute(data)`, also `window.osvizAggregateLayout`) packs hypervisors with the same groups into
  rigid sunflower "regions", then simulates regions: pulled to each group's circle (approximate minimal
  enclosing circle), pushed (capped) out of circles of groups they aren't in, collisions; the pull never
  fades, so impossible overlaps settle instead of inflating. Dots coloured by status (`--ok/--warn/--bad`),
  multi-aggregate dots ringed. Circles are unlabelled; the `.map-aggs` legend (built once, in page
  order) names them by colour: `--agg-1..8` (the reference categorical palette, status-like hues
  last), the rest neutral; unassigned grey. Dotted (`DOTTED`, `g.shared`) only for aggregates sharing
  a hypervisor with another. Legend rows are a grid (icon, name, count) so icons align with text.
  Hovering/focusing a legend entry or circle calls `highlight(group)` (circle, its dots, its entry). Clicking a dot calls
  `openAt()`. `test_map_layout_puts_each_dot_in_exactly_its_circles` runs the layout with the optional
  `py_mini_racer` (skipped without it).

### Flavour tool (`flavor_viz/`)

- `backend.FlavorBackend.inventory(refresh)` reads the shared `flavors` dataset (`shared.fetch_flavors()`:
  `compute.flavors(details=True, is_public="None", get_extra_specs=...)`, `"None"` = public and private,
  admin only; extra specs come with the list from 2.61, so `get_extra_specs` only when the cloud is
  older; `access_project_ids` on each private flavour via `get_flavor_access`, `WORKERS` at a time, None
  on failure, one warning), then `aggregates` and `hypervisors` (None with a warning on failure).
  `_project_names()` sets `projects` (id → name from the `projects` dataset; optional).
  `_instance_counts()` sets `instance_counts` (`{by_id, by_name, total}`, None with a warning on failure)
  from the `servers` dataset: `flavor_ref()` counts by embedded `original_name`
  (2.47+; the SDK copies it into `id`, so `id` is only used without it), else by ID.
  `viewmodel.instance_count()` adds both for a flavour; groups and the page total them, and `unmatched`
  is the rest of `total` (deleted flavours).
- Private flavours: `viewmodel.access()` gives `projects` (`[{id, name}]`, None if public or unreadable);
  rows get `.private` (yellow), groups `private`/`all_private`; the popup has a "Project access" section.
- `eligibility.py` ports Nova's `AggregateInstanceExtraSpecsFilter` and `extra_specs_ops.match()`:
  `requirements()` (scope `aggregate_instance_extra_specs:` or unscoped; other scopes ignored),
  `host_metadata()` (per host, every value of each key over its aggregates, with the aggregate names),
  `check()`. Numeric operators on non-numbers count as no match (Nova would raise).
- `viewmodel.build()`: `split_name()` (`NAME_RE`, exactly one dot) → groups by type, `None` = "Special
  cases" (last); flavours sorted by vcpus, ram, disk, name; `bars` relative to the group's maxima
  (`_pct()`, minimum 2% when non-zero); `eligible` counts. `detail()` gives one flavour's popup (rows,
  extra specs with `used`, `eligible`, `blocked` with the `failed` checks, `cli`).
- Groups are `<details class="group">` (an open one spans the row; `flavors.js` keeps it in the hash).
  Flavour rows are `a.size[data-panel]` linking to `/flavors/flavor?id=` (page, `flavor.html`); the JS
  fetches `/flavors/flavor/panel?id=` (`_flavor.html`) into `<dialog id="flavor-dialog">`. The popups
  reuse the last inventory for `POPUP_REUSE_SECONDS` (per worker); the index reads the shared datasets.
- The mock reuses `aggregate_viz.mock`'s aggregates and hypervisors.

### Usage tool (`usage_viz/`)

A port of the standalone `hypervisor_usage.py` report. `model.py` holds its dataclasses (`Snapshot` →
`Aggregate` → `Hypervisor` → `Instance`, plus `FlavorType`/`FlavorGroup` from `group_by_flavor()`),
and these are what the templates render. Unlike the other tools, it does not use API-name dicts.
`backend.collect(shared, warn, probe, since)` is the script's collection logic, built on the shared
datasets (`hypervisors`, `placement` for the VCPU inventories, `servers`, `aggregates`, `projects`, and
`flavors` only when servers carry flavour IDs, i.e. before 2.47), with `warn()` turned into snapshot
warnings; it returns `(aggregates, unplaced, oldest fetched_at)`, which is the snapshot's `collected_at`.
`UsageBackend.snapshot(refresh)` caches in a JSON file keyed by cloud and region, with a TTL. The file
lives in `OSVIZ_CACHE_DIR`, `$CACHE_DIRECTORY` or `~/.cache/osviz`. An `fcntl` lock lets one worker
collect while the others wait, and a memo keyed by file mtime avoids re-parsing. If `cache_problem()`
finds the directory unusable, each worker caches in memory and the problem is added to the snapshot
warnings. The tool keeps working; it never fails on the cache.

Views never collect inline. They call `cached()` (fresh data, or None, with no OpenStack calls). If that
returns None, `start(since, asked)` launches a daemon thread unless any worker is already collecting
(`running()` tests the flock with `LOCK_NB`). The view returns `usage/collecting.html` (202), whose
`collecting.js` polls `GET /usage/collect-status` (which calls `start()`, so it restarts a lost
collection) and then calls `location.replace(next)`. `status()` returns `ready` once data collected at
or after `since` exists, `error` if `<cache>.error.json` (shared by all workers) is newer than `asked`,
otherwise `running` or `idle`. `POST /refresh` uses `since = asked = now`, so old data doesn't count.
URL timestamps are rounded **down** (`_stamp()`).

Hypervisor details: Kernels: `collect()` calls `load_kernels()` (the `KernelProbe`) during the
background collection and sets `Hypervisor.host_ip`/`kernel_address`/`kernel`/`sys_descr`/`kernel_error`/
`kernel_history` (a copy taken at collection time); `Snapshot.kernels_known` and `kernel_versions()`
(numeric `version_key()` order). `/usage/hypervisors` ("All hypervisors" tab, `all_hypervisor_rows()`)
lists every hypervisor with aggregates, instances, vCPUs and kernel, `?kernel=<version>` (or `-`, none
reported; unknown values show all) and `?empty=1` (no instances) filter, and `[data-autosubmit]` submits on change.
`/usage/hypervisors.csv` exports the same rows (`hypervisors_csv()`, `CSV_COLUMNS`, cells via
`display.csv_cell()`, the formula-neutralising helper the address tool's CSV uses too).

`Snapshot.hypervisor_slug()` and `hypervisor_by_slug()` (cached per snapshot, never
written to the cache file) and `model.flavor_summary()` feed `templates/usage/_hypervisor.html` (via `hypervisor_context()`, which also
gives `cli`, the `hypervisor show`/`server list --host` commands; `usage.js` calls `osvizCopy.refresh()`
after inserting the fragment; `_layout.html` adds `html.js` so the copy buttons show). That
template is rendered as a page (`/usage/hypervisors/<slug>`) and as a fragment
(`/usage/hypervisors/<slug>/panel`, which never waits for a collection: it returns 202 with a message
and starts one). The fragment goes into the layout's `#usage-panel`. In `flavor_type.html`, links are
`a.hv-link[data-panel]`, and `usage.js` intercepts them with `preventDefault`, which also suppresses
the loading overlay. `snapshot(refresh)` is the blocking equivalent, used
by tests. `MockBackend(delay)` has the same interface. **Bump
`CACHE_VERSION` when the cached shape changes.** Aggregates and flavor types get unique URL slugs from
`assign_slugs()`. `POST /usage/refresh` recollects and redirects only to paths under `/usage/`.
Templates import macros `with context` (they need `fmt`). `static/usage.js` uses event delegation, not
inline handlers.

### Resource inventory tool (`resource_viz/`)

- `backend.ResourceBackend.inventory(refresh)` reads the shared `placement` dataset
  (`shared.fetch_placement()`: `GET /resource_providers` at Placement microversion 1.14, for
  `parent_provider_uuid`/`root_provider_uuid`, through `conn.placement.get()`, which does **not** raise on
  an error status, so `_placement_get()` calls `openstack.exceptions.raise_from_response()`; then
  `/resource_providers/<uuid>/inventories` and `/usages` per provider in a `ThreadPoolExecutor`
  (`WORKERS`); a failure sets that provider's `error`, one summary warning). The `hypervisors` dataset is
  optional (a warning).
- `viewmodel.build(inventory, filter_text)`: root providers become cells, children go into their root's
  `children`. Hypervisors match by UUID, else `hypervisor_hostname` == provider name; unmatched
  hypervisors get a cell with an error. Sorted with `natural_key()`. `resource()`: capacity =
  (total − reserved) × allocation_ratio, levels at `LEVEL_WARN`/`LEVEL_BAD`, `CLASS_ORDER` first.
  `matches()` (case-insensitive substring of `search` = name + compute host) sets `shown`; the page
  renders non-matching cells `hidden`, and `static/resources.js` applies the same test to
  `data-search` as you type, keeping `?filter=` in the URL with `replaceState`.
- Details (`<details>`, not a clickable card) hold copy buttons and `resource provider show` /
  `inventory list` / `usage show` commands. An open one makes its cell span the grid row
  (`.cell:has(> .cell-details[open])`, plus `.expanded` from a capturing `toggle` listener in
  `resources.js` for browsers without `:has()`); `table.inv` keeps its natural width. The
  `[data-close-details]` button at the end closes it (shown only under `html.js`).
- Each hypervisor's name links to `/resources/hosts/<host>/instances` (`/api/hosts/<host>/instances`;
  `HOST_RE`, else 404): `ResourceBackend.instances(host, refresh)` = the shared `servers` dataset filtered
  on `OS-EXT-SRV-ATTR:host` plus image names (`get_image` per unique ID; failures give None and one
  warning). `viewmodel.instances()` gives the CLI's columns (`networks()` like its Networks column),
  sorted by name; `instances.html` links names to `instance.index` when that tool is enabled. The mock's
  `SERVERS` reuse the instance tool's demo IDs.

### Instance tool (`instance_viz/`)

Same `backend → viewmodel → template + JS` flow and API-name dicts as the Octavia tool.

- `backend.InstanceBackend.search(query)`: a UUID is tried with `get_server` first, then the name is
  matched with Nova's regex filter (`name_pattern()` anchors it, escapes only metacharacters and turns letters into `[xX]` classes, since
  the database decides whether Nova's regex ignores case) in `all_projects`, falling back to the own
  project on 403. Names match ignoring case; exact-case matches sort first.
  Candidates carry `project_name` from Keystone (None if forbidden). `lookup()` in `__init__.py` returns
  candidates, and a topology only when there is exactly one.
- `topology(server_id)`: ports by `device_id`; per network, subnets, `network:dhcp` ports and
  `network_hosting_dhcp_agents`; routers found from interface ports (`ROUTER_INTERFACE_OWNERS`, one
  query per owner) with `routers_hosting_l3_agents` and `network:router_gateway` ports (their
  `binding:host_id` is the OVN chassis). Security groups come from the ports' `security_groups`, and
  volumes from `os-extended-volumes:volumes_attached`. The hypervisor is found by
  `hypervisor_hostname_pattern` (microversion ≤ 2.87) and matched exactly. Everything after the server
  and its ports goes through `optional()`, so a failure becomes one warning per label.
  `SERVER_HIDDEN` strips `user_data` and `adminPass`.
- Popups carry `cli` (`display.cli()` commands), shown at the top of the panel by `cli_lines`. Rows
  carry `copy_text`: `_rows()` takes `(key, value)` or `(key, value, copy)`; by default a single-token
  value of a `COPY_KEYS` key (raw sections get it from `display.rows()`). `instance.js` calls
  `osvizCopy.refresh(panelBody)` after cloning.
- `viewmodel.build()`: cards keep little on screen (kind, title, `sub`, badges, chips). Their details
  go in popups (`pops`, shown in the side panel: sections of `rows`, `table`, `text` or collapsed `raw`), rendered once each as
  `<template id="pop-N">` and referenced by `pop_id`. Chips (L3/DHCP hosts, FIPs, flavor) can have
  their own. **Don't name a dict key `pop`, `items`, `keys`, `values` or `copy`**, because Jinja resolves
  `n.pop` to the dict method. Horizon links go into the card's popup. Only subnets used by the instance
  or a router get cards. The others are listed in the network popup. Edges: router → subnet (falling
  back to the network card), subnet → port, port → instance, instance → sg / hypervisor / volume.
  Host chips beyond `MAX_HOST_CHIPS` fold into "+N more".
- `static/instance.js`: one `#info-panel` side panel. Click, Enter or Space on any `data-pop` card or chip
  shows its template there (switching if another is open), and the same again, × or Esc closes it. The panel
  is fixed at the window's full height, with `body.info-open` narrowing the page beside it (a full-screen
  sheet at 900px or less), so its content can't end up off screen or over the diagram. It highlights the
  edges of the hovered card, else the open one, and draws edges like `octavia/diagram.js`.

### Address tool (`address_viz/`)

- `backend.AddressBackend.find(query)`: `parse()` (IP, or host name; underscores allowed for instance
  names) raises `InvalidQuery` (400). Addresses → `net.ports(fixed_ips=["ip_address=…"])` and
  `net.ips(floating_ip_address=…)` → port; only `compute:`/`baremetal:` owners map to servers, other ports
  become `notes`. A host name is resolved with `resolve()` (overridable; tests stub it) and also matched by
  name (whole and first label, `instance_viz.backend.name_pattern`, all projects with 403 fallback). Rows
  carry `user_name`/`project_name` from Keystone (None if forbidden) and `matched_by` reasons. `dns_error`
  is only shown when nothing matched. Reuses `instance_viz`'s `SERVER_HIDDEN`.
- `find(query, mode)`: `MODES` is `address` (default) or `regex`. Regex mode (`kind == "regex"`):
  `compile_pattern()` (Python `re`, `IGNORECASE`, `search`, ≤ `MAX_PATTERN`; else `InvalidQuery`), applied
  locally by `regex_matches()` to `_all_names()` (`servers(details=False, all_projects=True)`, 403 → own
  project), never Nova's DB-regex name filter. Capped at `MAX_REGEX_MATCHES` with a note.
- `find(query, mode, deleted)` (`?deleted=1`, "Include deleted"): `_deleted()` lists Nova's deleted rows
  (`servers(deleted_only=True, all_projects=True, ...)`): addresses via `address_filter()` (Nova's `ip`/`ip6`
  regex over the info cache, anchored and escaped; Neutron has no ports left), names like `_by_name()`, regex
  via an ID-and-name listing then `id=` per match. Rows come from the listing (`get_server` 404s) and every row
  has `deleted`/`deleted_at` (`OS-SRV-USG:terminated_at`); a port whose device is a found deleted instance
  merges into its row instead of the "no longer exists" note. 403 → `DELETED_FORBIDDEN` note, live results
  kept. `sort_instances()` puts live before deleted, newest deleted first. Deleted rows get no instance-tool
  or console link. The result cache key includes `deleted`; the CSV has `deleted_at`.
- `/address/export.csv` (`to_csv()`, `CSV_COLUMNS`, formula-neutralising `display.csv_cell()`): header-only CSV when
  nothing matched, plain-text error for 400/502. The link has `download`, which `loading.js` skips.
  Instance IDs have the suite's copy buttons (`osviz/_copy.html`, `copy.js`).
- `cache.ResultCache`: the page and `/api/lookup` always search afresh and `put()` 200/404 results; the
  CSV export `get()`s them (else searches and caches). Files are `<cache dir>/instance-search/<sha256 of
  scope, mode, query>.json` (scope = `client.describe()`, `"demo"` for the mock), written atomically
  with mode 0600, so any gunicorn worker can serve the export. Expiry by mtime against the TTL;
  `_purge()` sweeps stale files at most once a minute. Unusable directory → per-worker memory. The
  blueprint gets it from `make_cache(backend)` (tests patch it, or pass `blueprint(backend, cache)`).
  `tests/conftest.py` points `OSVIZ_CACHE_DIR` at a temporary directory for every test.
- The template links the ID to `instance.index` only when the instance tool is enabled (`osviz_tools`).
- `mock.py` reuses the instance tool's demo server IDs so the links work in demo mode.

### Bare metal tool (`baremetal_viz/`)

- `backend.BaremetalBackend`: `nodes()` (`baremetal.nodes(details=True)`), `find(query)` (`classify()`: `uuid` →
  `get_node`, else `nodes(instance_id=)`; `mac` (`normalise_mac()`) → `ports`/`port_groups(address=)` → node;
  `address`/`name` → `get_node(name)`, else nodes whose `viewmodel.bmc()` host matches; `{nodes, matched_by}`),
  `by_instance(server_id)`, and `node(node_id)` (None if absent): ports (with `vif`, the Neutron port from
  `internal_info.tenant_vif_port_id`), port groups, conductor, chassis, `_inventory()` (`get_node_inventory`, else
  `baremetal_introspection.get_introspection_data`, else a **note**), firmware, `_bios()` (raw GET at
  `BIOS_MICROVERSION`, `raise_from_response`), volume connectors/targets, instance (Nova + Keystone),
  `networks`; all but the node go through `optional()` (one warning per label). `sanitise()` hides values of
  `SECRET_RE` keys at any depth (passwords, tokens, keys, SNMP community, `configdrive`), keeps Ironic's
  `******`, drops `links`; everything from Ironic passes through it.
- `viewmodel.bmc(node, inventory)`: the first `BMC_FIELDS` `driver_info` address (`_split_address()`: URL,
  host, `host:port`, `[v6]:port`), `<prefix>_port`/`_username`, `web_url` (`https://host/`, a URL keeps its
  scheme and non-default port), the inspected `bmc_address`/`bmc_v6address`/`bmc_mac`, `mismatch`, and
  `commands` (`ipmitool` for IPMI, Redfish `curl` otherwise; `PASSWORD` placeholder, `shlex.join`). Falls back
  to the inspected address. `hardware()`: `system_vendor` etc. from the inventory, else `properties`; NICs
  joined to Ironic ports by MAC and to LLDP (`parsed_lldp` or `all_interfaces[].lldp_processed`). `badges()`
  (`PROVISION`/`POWER`), `list_rows()`, `totals()`, `card()`.
- Routes: `/` (list, or `?q=`: one match redirects to the card, none 404, invalid 400), `/node/<id>`
  (`NODE_ID_RE`), `/instance/<uuid>` (redirect), `/api/nodes[?q=]`, `/api/node/<id>` (adds `bmc`). Failures
  `reset()` and 502. `node.html` is the card; `_search.html` the shared header.
- The instance tool's `topology()` adds `baremetal` (`{node, inventory}`, `_baremetal()`; the inventory is
  silent when missing) and `viewmodel.baremetal()` replaces the hypervisor card with a "Bare metal node" card
  (model, serial, BMC chip; popup `baremetal_node` renders the card link, the BMC web UI is a pop link).
- The mock's `bm-node-01` runs `BM_INSTANCE` (`bm-db-01`), shared with the instance and address mocks
  (its VIF is on the instance mock's `db-net`); the address mock's deleted `legacy-db` ran on `bm-node-03`.

### Migrations tool (`migration_viz/`)

- `backend.MigrationBackend.recent()`: one `conn.compute.migrations(changes_since=…)` call (the SDK
  negotiates up to microversion 2.80; `changes-since` filters on `updated_at` from 2.59), filtered again
  locally. Nova timestamps are naive UTC; `parse_time()` makes them aware. Instance names: an
  in-memory cache per worker (`NAME_TTL`), filled by `get_server` per new UUID, or one
  `servers(details=False, all_projects=True)` listing when more than `BULK_NAMES` are unknown. A 404
  caches None (deleted); any other failure stops the lookups, adds one warning and isn't cached.
- `viewmodel.state()` maps Nova statuses to `running`/`queued`/`failed`/`waiting` (`finished`, awaiting
  resize confirmation)/`done`/`other`, which become the `mig-<state>` CSS classes (colour via `--mig`;
  queued uses the tool's own yellow `--queued`). Running and queued rows have a ticking
  `.elapsed[data-since]` (since `created_at`), others show `updated_at - created_at`. When the logs tool is
  enabled, the source cell links to a Text log search for the instance UUID on the source host over
  `log_window()` (`LOG_MARGIN` either side; `to` empty, meaning now, while it runs).
- Instance UUIDs have copy buttons; `migrations.js` calls `osvizCopy.refresh()` after each swap.
- `/migrations/table` renders only `_table.html`, which `index.html` also includes. `migrations.js`
  swaps it in every `REFRESH_SECONDS` (paused while the tab is hidden), ticks the timers every second
  using the server clock (`data-server-now`, to correct browser clock skew), and keeps a 502's error
  fragment. A `<noscript>` meta refresh covers no-JS.
- `history(instance_id)`: `conn.compute.migrations(server_id=…)` (the SDK sends `instance_uuid`), no
  `changes-since`, filtered again locally; same shape as `recent()` with `instance_id` set and `hours`
  None. `/migrations/instance/<uuid>` (and `/table`, `/api/instance/<uuid>`; non-UUIDs 404) reuse
  `index.html`/`_table.html` via `instance_id` and `table_url`; `build()` sorts it newest first. The
  instance tool's header links there when the migrations tool is enabled. The mock gives `web-01`
  (instance tool demo ID) older migrations.

### Provider network commands (`network_viz/`)

- Writes commands only; OpenStack is just read. `backend.NetworkBackend`: `projects(refresh)` (the shared
  `projects` dataset with `fetched_at`) and `existing(refresh)` (every network with its provider attributes,
  `segments` and port security, every subnet with its settings, and the `access_as_shared` RBAC policies, a
  few fields each, cached per worker for `EXISTING_TTL`, since the
  page asks on each form change). Both are optional in the view: failures become page warnings (projects
  also `reset()`), and the commands are still written.
- Defaults: the suite's settings file (`osviz/settings.py`: `SettingsFile.shared()` reads `OSVIZ_CONFIG`,
  default `/etc/osviz/osviz.yaml`, optional, one section per tool, re-read on change, `SettingsError`;
  `deploy/osviz.yaml.example`, `install.sh --settings`). `commands.defaults(section)` checks the `networks:`
  section into `Defaults` (`DefaultsError`; the page falls back to the built-in `Defaults()` with a warning).
- `commands.form_from(args, defaults)`: a first visit (no `vlan` field) gets the default physnet and DNS;
  `dhcp` and `no_port_security` are a hidden `0` before the checkbox's `1` (the last wins); `project` repeats. `allocation_pool()` fills an empty start/end of the range from the prefix (usable addresses less the gateway) and checks it (`errors["pool"]`). `build(form, defaults,
  existing, projects)` → `{missing, errors (by field), warnings (clashes: VLAN on the physnet, name, overlapping
  prefix), notes, commands: [{text, note}], script}`; `commands` stays empty until the required fields are
  filled and valid. `_match()` finds a network already on the VLAN of the physnet: then `mode` is `modify`
  (`_modify()`: `network set`/`subnet set` by ID with only what differs, an empty name/gateway/range keeping
  the current one; `subnet create` when no subnet has the prefix; RBAC create for new projects and `rbac delete`
  (`remove`) for policies of projects not chosen), else `create` (`_create()`). Commands carry `comment` for
  the script. Commands come from `display.cli()` (shell-quoted); `script` is all of them with
  `# Share with project <name>` comments, for **Copy all**.
- `templates/networks/_output.html` is included by `index.html` and rendered alone by `/networks/commands`;
  `static/networks.js` fetches it as the form changes (debounced), replaces `#net-output`, keeps the form in
  the URL with `replaceState`, calls `osvizCopy.refresh()`, and filters the project checkboxes (checked ones
  stay visible). `/networks/api/commands` is the JSON form (400 until complete).

### Log search tool (`logs_viz/`)

The only tool that talks to something besides OpenStack. OpenSearch is reached with `opensearch-py`
(`make_opensearch(config)`, one client per backend, rebuilt when the settings change; tests inject
`LogBackend(factory=...)`) and its own settings, never the OpenStack credential. Credentials are optional
(the production cluster, OpenSearch 2.19 on plain HTTP, accepts anonymous searches, `Config.auth ==
"anonymous"`); otherwise `username`/`password` (basic auth, `http_auth`) or `api_key` (`Authorization:
ApiKey <key>` header, 3.7+). The query shape follows a known-working opensearchpy script: `match_phrase`
on the host and program fields. OpenSearch failures (opensearchpy `TransportError`, read duck-typed via
`status_code`/`info`; a non-int status is a connection error) raise `SearchError(message, status)` (400
when OpenSearch rejected the query, 503 for a config problem, else 502, with hints for a 404 from
Dashboards or a missing index) and do **not** call `backend.reset()`.

- `config.py`: `ConfigFile` parses `/etc/osviz/opensearch.yaml` (`OSVIZ_OPENSEARCH_CONFIG`) with
  PyYAML, re-parsing when its mtime changes, and reports problems via `problem()` (shown on the page; the
  app still starts). `Config.describe()` and `repr()` never include the password or key, and passwords
  aren't stripped. `REPLACE_ME` counts as unset. Field names (`timestamp`, `host`, `program`,
  `message`; defaults are Kolla's `@timestamp`, `Hostname`, `programname`, `Payload`) and `programs` (the
  program list, default `config.PROGRAMS`) are configurable; `get_path()` reads dotted paths from
  `_source`.
- `backend.build_query()`: time `range` filter between `start` and `end` (OpenSearch dates: `now-24h`,
  `now` or ISO `…Z`), `match_phrase` on the host, `program_filter()` (`*` = none, `name*` = case-insensitive
  `prefix`, else `match_phrase`), and an optional `regexp` on the message field wrapped as
  `.*(<pattern>).*` with `flags: NONE`, or in `text` mode (`mode=text`, `MODES`) a `match_phrase` on the
  message field: a regex can't match a UUID on the analysed `Payload` (it is split at the hyphens into
  several tokens), but a phrase can. The newest `max_results` hits come from one `search()`, not
  `helpers.scan`. An FQDN host also matches its short name (`host_filter()`). An empty result gets
  warnings from `explain_empty()`: no index matched (`_shards.total == 0`), or a configured field the search
  used is missing (`field_caps`), because both otherwise return 0 hits silently. Only the message regex is
  matched per token on an analysed field; whole-line matching on `Payload.keyword` worked on the real cluster
  but took 17 s or more, so it is not done. Highlights use the private-use characters `MARK_START`/`MARK_END`, and
  `viewmodel.segments()` splits on them, so the template escapes everything and OpenSearch never
  supplies markup.
- `LogBackend.hosts()`: host suggestions from Nova compute services, Neutron agents and Cinder
  services (each optional, `host@backend` stripped), role `hypervisor` if it runs `nova-compute`, else
  `control`. Cached in memory for `HOSTS_TTL` (`HOSTS_RETRY` when every source failed, which also
  resets the OpenStack connection). `match_hosts()` ranks exact, prefix, then substring matches.
- Routes: `/logs/` (form + results), `/logs/api/search`, `/logs/api/hosts?q=` (autocomplete).
  `parse_args(args, programs)` validates and sets `form["start"]`/`form["end"]`: `range` is a key of
  `RANGES` (default `24h`) or `custom` with `from`/`to` (`datetime-local` values read as UTC; an empty
  `to` is `now`). The program must be `*` or in the program list. Every field is optional. The "Ignore
  case" checkbox is paired with a hidden `ci=0` and the last value wins. `link_args()` gives result links
  (host/program) the rest of the search.
- `static/logs.js`: shows the From/To fields only for `custom` (disabled otherwise, so they aren't
  submitted), and an ARIA combobox on `#host` (debounced fetch, per-query cache, stale responses
  dropped, Enter picks a suggestion with `preventDefault` instead of submitting).
- `deploy/opensearch-token.py` (stdlib only, OpenSearch 3.7+ only): prompts for username and
  password, `POST /_plugins/_security/api/apitokens` with read-only permissions, tests the key with a
  `_search`, and prints the key or writes a complete `opensearch.yaml` (`--output`, mode 0600).
- Debug logging: `LogBackend(debug=apilog.parse_mode(OSVIZ_DEBUG))`, set in `_make_backend()`, because
  OpenSearch doesn't go through the SDK session that `apilog.instrument()` wraps. Each request is logged
  on `osviz.opensearch` as a replayable `curl` command (`curl_command()`, with `<password>`/`<api_key>`
  placeholders, never the secret). `http` mode adds response bodies up to `DEBUG_BODY_LIMIT`. One
  summary line per search is always logged on `logs_viz.backend`.
- The mock applies Python `re` as an approximation of Lucene regex.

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
- `viewmodel.section(..., cli=[...])`: every section lists the `display.cli()` commands showing the same
  (`loadbalancer show`, `listener stats show`, `member show <pool> <member>`, `server show`, ...);
  `_node.html` renders them with `cli_lines` inside the hidden section, so the panel's copy includes them,
  and `diagram.js` calls `osvizCopy.refresh()` after cloning. `instance_summary()` rows carry `copy_text`.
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

## Deployment

`deploy/install.sh` is the supported install and update path. It's idempotent, and it renders
`deploy/osviz.service` and `deploy/nginx-osviz.conf` with `sed` substitutions. **Keep the literal
strings it matches**: `/opt/osviz`, `Group=www-data`, `Environment=OS_CLOUD=osviz`, the commented
`#Environment=OSVIZ_HORIZON_URL=` and `#Environment=OSVIZ_TOOLS=` lines,
`server_name osviz.example.com;` (on both server blocks), the site's `#include /etc/nginx/osviz-okta.conf;`
and `#include /etc/nginx/osviz-okta-auth.conf;` lines (`#` right after the indentation), `127.0.0.1:4180`
and `/etc/nginx/osviz-` in the Okta snippets, and `/usr/local/bin/oauth2-proxy` and `/etc/osviz/` in
`deploy/osviz-oauth2-proxy.service`. The nginx site serves HTTPS on 443 from
`/etc/osviz/tls/{fullchain,privkey}.pem` and answers ACME challenges on port 80 from
`/var/www/letsencrypt`, redirecting everything else. These paths aren't substituted but must match
`TLS_DIR`/`ACME_ROOT` in `install.sh`. Its TLS step links `TLS_DIR` to `--tls-cert`/`--tls-key`, else
`/etc/letsencrypt/live/<server name>/`, else keeps what is there, else makes a 30-day self-signed pair
so nginx can start and serve the challenge. Its nginx step updates an installed site that `shipped_site()`
recognises as unedited (with `server_name` and the socket path normalised back, its hash equals
`/etc/osviz/nginx-site.sha256`, written at each install, or any `deploy/nginx-osviz.conf` in the
checkout's git history), keeps an edited one (warning; `--force-nginx` replaces it) and makes
`sites-enabled/osviz` a link (an unedited copy there is replaced). `--opensearch-config FILE` installs `/etc/osviz/opensearch.yaml`
and `--snmp-config FILE` `/etc/osviz/snmp.yaml` (root:osviz 0640, kept like `clouds.yaml`).
Okta sign-in (`--okta-config FILE`, `OKTA.md` is the manual version): `deploy/okta_config.py` (run
with PyYAML, the venv's Python if it has it) validates `okta.yaml` (`deploy/okta.yaml.example`; unknown
keys, `REPLACE_ME` and the example domain are errors; `extra` passes any other oauth2-proxy setting)
and renders oauth2-proxy's TOML config, printing the listen address, *before* anything changes; then
`/etc/osviz/okta.yaml` (root 0600, kept, so later runs keep Okta on), `/etc/osviz/oauth2-proxy.cfg`,
`<service>-oauth2-proxy.service` (`DynamicUser`, config via `LoadCredential`) and the nginx snippets
`deploy/nginx-osviz-okta.conf` (server block: `/oauth2/` locations, open `/healthz`) and
`nginx-osviz-okta-auth.conf` (`location /`: `auth_request`), which the site's include lines (uncommented
by the installer, re-commented by `shipped_site()`'s normalisation) load. `--no-okta` undoes it (keeps
`okta.yaml.disabled`). The health check also pings oauth2-proxy and expects `/` to redirect to Okta.
`tests/test_okta_config.py` covers the renderer and the literal lines. It reads the tool packages from `TOOL_MODULES` with `ast`, so
there's no list to maintain. Test it without root using
`deploy/install.sh --destdir /tmp/stage --skip-venv` (it writes files only), or with `--dry-run`. It
passes `shellcheck`.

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
  Flask. Note `tests/test_instances.py` tests the **Octavia** tool's member → port/instance lookup;
  the instance tool's tests are in `tests/test_instance_tool.py`. The app's shared client is
  `app.config["OSVIZ_CLIENT"]`.
