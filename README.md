# OpenStack Visualiser

A small suite of read-only OpenStack views. It is one Flask application,
served by one gunicorn service behind nginx, with one set of OpenStack
credentials. The portal page at `/` links to each tool:

| Path           | Tool                                                                      |
|----------------|---------------------------------------------------------------------------|
| `/`            | Portal: a card per tool, plus a configuration warning if credentials can't be found |
| `/octavia/`    | [Octavia load balancers](#octavia-load-balancers): look up a load balancer by IP or DNS name and draw its topology |
| `/aggregates/` | [Host aggregates](#host-aggregates): every Nova aggregate and its hypervisors |

Every page has the same navigation bar, which shows the cloud and region in
use. Tools are self-contained packages registered in `osviz/tools.py`, so
more can be added later without touching nginx (see
[Adding a tool](#adding-a-tool)).

## Layout

```
wsgi.py                     gunicorn entry point for the whole suite (with ProxyFix)
osviz/__init__.py           create_app(): portal, shared connection, mounts each tool
osviz/tools.py              the tool registry (TOOL_MODULES) and the Tool record
osviz/client.py             shared lazy SDK connection, clouds.yaml checks, Backend base
osviz/apilog.py             debug logging of OpenStack API requests
osviz/display.py            shared value formatting for detail tables
osviz/templates/osviz/      portal page and the navigation bar included by every tool
osviz/static/osviz.css      colour tokens (light/dark), base page, navigation, portal
octavia_viz/                Octavia tool: resolve, backend, viewmodel, mock, templates, static
aggregate_viz/              aggregates tool: backend, viewmodel, mock, templates, static
deploy/                     nginx site, systemd unit, clouds.yaml example
tests/                      pytest suite (runs against the demo data)
```

## Running locally

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt

# Demo data in every tool, no cloud needed:
OSVIZ_MOCK=1 flask --app wsgi run

# A real cloud (any openstacksdk configuration works):
export OS_CLOUD=mycloud          # entry from clouds.yaml
flask --app wsgi run
```

Open http://127.0.0.1:5000/. In demo mode, try
http://127.0.0.1:5000/octavia/?q=203.0.113.25.

Run the tests with `pip install pytest && pytest`.

## Configuration

All tools share these settings:

| Variable                | Purpose                                             |
|-------------------------|-----------------------------------------------------|
| `OS_CLOUD`, `OS_*`      | Standard openstacksdk settings                      |
| `OS_CLIENT_CONFIG_FILE` | Path to `clouds.yaml`                               |
| `OSVIZ_CLOUD`           | Cloud name. Overrides `OS_CLOUD`                    |
| `OSVIZ_REGION`          | Region name                                         |
| `OSVIZ_MOCK`            | `1` serves the built-in demo data in every tool     |
| `OSVIZ_TOOLS`           | Comma-separated tools to enable, e.g. `octavia` (default: all) |
| `OSVIZ_HORIZON_URL`     | Horizon base URL, e.g. `https://horizon.example.com/dashboard`; links resources to Horizon |
| `OSVIZ_DEBUG`           | `1` logs every OpenStack API request; `http` also logs headers and bodies (see below) |

**Permissions:** the suite only reads, but it uses one credential for
everything, so that credential needs whatever the most demanding enabled tool
needs. The portal lists each tool's needs:

* **Host aggregates** need Nova **admin**, because listing aggregates,
  hypervisors and compute services is admin-only in Nova's default policy.
  To avoid giving the suite an admin credential, grant a read-only role
  through a Nova policy override for `os_compute_api:os-aggregates:index`,
  `os_compute_api:os-hypervisors:list-detail` and
  `os_compute_api:os-services:list`, after checking the rule names for your
  release with `oslopolicy-policy-generator --namespace nova`.
* **Octavia load balancers** need Octavia, Neutron and Nova read access. A
  project-scoped `reader` sees only that project. An admin, or a cloud-wide
  reader such as `load-balancer_global_observer`, can look up any load
  balancer. Amphora details always need admin.

If you'd rather not hold an admin credential, set `OSVIZ_TOOLS=octavia` and
use a reader credential.

## Deploying with nginx

```bash
sudo useradd --system --home /opt/osviz osviz
sudo mkdir -p /opt/osviz /etc/osviz
sudo cp -r wsgi.py osviz octavia_viz aggregate_viz requirements.txt /opt/osviz/
sudo python3 -m venv /opt/osviz/venv
sudo /opt/osviz/venv/bin/pip install -r /opt/osviz/requirements.txt

sudo cp deploy/clouds.yaml.example /etc/osviz/clouds.yaml   # then edit
sudo chown root:osviz /etc/osviz/clouds.yaml && sudo chmod 640 /etc/osviz/clouds.yaml

sudo cp deploy/osviz.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now osviz

sudo cp deploy/nginx-osviz.conf /etc/nginx/sites-available/osviz
sudo ln -s /etc/nginx/sites-available/osviz /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

gunicorn listens on `/run/osviz/gunicorn.sock`. The socket is group-owned by
`www-data` so nginx can reach it; change `Group=` on distributions where nginx
runs as `nginx`.

nginx proxies the whole site, including static files, to that one socket.
Flask serves the static files with a one-hour cache header. New tools
therefore appear without any nginx change. The nginx config also shows how to
host the suite under a sub-path of an existing site using
`X-Forwarded-Prefix`.

The suite shows internal addresses and topology and may hold an admin
credential, so use the `allow`/`deny` or `auth_basic` lines in the nginx
config, or put it behind your SSO proxy.

### Upgrading from release 1 or 2

Releases 1 and 2 ran only the Octavia tool, as the `octavia-viz` service at
`/`. To move to the suite:

1. Install as above. The service is now `osviz`, the user is `osviz`, the
   code is in `/opt/osviz` and the credentials are in `/etc/osviz/clouds.yaml`
   with cloud name `osviz`.
2. Rename environment variables: `OCTAVIA_VIZ_CLOUD`, `_REGION`, `_MOCK`,
   `_DEBUG` and `_HORIZON_URL` become `OSVIZ_CLOUD`, `OSVIZ_REGION` and so on.
3. Replace the old nginx site with `deploy/nginx-osviz.conf`, then stop and
   disable `octavia-viz`.

The Octavia tool now lives at `/octavia/`. Old links such as `/?q=203.0.113.25`
are redirected there. Deep links that also carry a `#…` fragment keep it,
because browsers re-attach the fragment after a redirect.

## Adding a tool

1. Create a package, e.g. `network_viz/`, with:
   * `blueprint(backend)`, returning a Flask `Blueprint` named after the slug,
     with `template_folder="templates"` and `static_folder="static"`. Put its
     templates in `templates/<slug>/` so names can't collide.
   * a backend class subclassing `osviz.client.Backend`. Use `self.conn` for
     the shared SDK connection and `self.timed(...)` for debug summaries.
   * a `MockBackend` with demo data, so `OSVIZ_MOCK=1` and the tests work.
   * `TOOL = osviz.tools.Tool(slug=..., title=..., nav=..., description=...,
     needs=..., make_backend=..., make_mock=..., blueprint=...)`.
2. Add the package name to `TOOL_MODULES` in `osviz/tools.py`.
3. In its templates, include `osviz/_nav.html` at the top of `<body>` and load
   `url_for('static', filename='osviz.css')` before the tool's own CSS.
4. Copy the package into `/opt/osviz` and restart `osviz`. The tool appears on
   the portal and in the navigation bar at `/<slug>/`.

## Octavia load balancers

Served at `/octavia/`. Enter a VIP, floating IP or DNS name and the tool draws
the load balancer's topology:

```
                 Load balancer
                ┌──────┴──────┐
           Listener        Listener
            │     ╎ L7 redirect │
          Pool ●●○        Pool ●●●        Pool ●       ← all pools on one level
            │  (click a pool to expand)
   ┌─ web-pool ─────────┐
   │  HM   M1   M2   M3 │                              ← members of selected pools
   └────────────────────┘
```

The diagram reads from top to bottom. All pools sit on one level. Each pool
card shows a coloured dot per member and a **Members (n)** link. Clicking the
pool, or the link, shows that pool's health monitor and members in the tier
below, and several pools can be open at once. **Show all members** and
**Hide all members** open or close every pool. Without JavaScript, all
members are shown.

Every card shows operating and provisioning status in colour and has links
to more information. Clicking one opens a **floating details panel** over the
diagram, so the cards and the layout stay put. The panel:

* takes most of the right-hand side of the window by default; drag its
  header to move it and its corner to resize it
* has a tab for each of that card's sections (arrow keys switch tabs)
* closes with × or Esc, or by clicking the same link again
* fills the screen on phones
* updates the URL (e.g. `#member-<id>--instance`). Opening that link shows the
  same panel and opens the member's pool if needed.

| Card           | Detail sections                                        |
|----------------|--------------------------------------------------------|
| Load balancer  | Details, Statistics, Floating IPs, Amphorae            |
| Listener       | Details, Statistics, L7 policies (with their rules)    |
| Pool           | Details (algorithm, session persistence, TLS…)        |
| Health monitor | Details                                                |
| Member         | Details, Instance, Instance details, Port, plus a Horizon link if `OSVIZ_HORIZON_URL` is set |

Lines show the relationships. Solid lines go to default pools and members,
dashed blue lines are L7 `REDIRECT_TO_POOL` policies, and dotted lines go to
health monitors and to pools that no listener uses. Hovering over a card
highlights its connections, and lines to unhealthy members are coloured.

### How the lookup works

1. The input is checked to be an IP address or a valid DNS name. DNS names
   are resolved and every resulting IPv4 and IPv6 address is tried.
2. For each address it looks for load balancers with `vip_address == address`.
3. If nothing matches, it looks the address up as a Neutron floating IP and
   finds the load balancer whose `vip_port_id` is the floating IP's port.
4. For each load balancer it fetches the listeners, L7 policies and rules,
   pools, health monitors and members. If the account has permission it also
   fetches statistics, floating IPs and amphorae. When one of these optional
   calls fails, the page shows a warning and still renders.
5. For each member it looks up the Neutron port with the member's address,
   narrowed by `subnet_id` when the member has one. Without a `subnet_id`,
   ports on the VIP network are preferred. If the port's `device_owner` is
   `compute:*` or `baremetal:*`, it fetches the Nova instance. The member
   card's **Instance** section shows status, power state, compute host,
   flavor, image, addresses and any fault. **Instance details** has every
   field, and **Port** shows the Neutron port. Members outside OpenStack, or
   on ports with no instance, get a note explaining why. `user_data` and
   `adminPass` are never shown or returned by the API.

`GET /octavia/api/lookup?q=<ip-or-name>` returns the same data as JSON.

## Host aggregates

Served at `/aggregates/`. The top level shows every host aggregate in the
cloud as a card with:

* its availability zone, number of hosts and hypervisors up
* vCPU and RAM usage summed over its hypervisors
* its metadata (e.g. `ssd=true`)
* a status dot per hypervisor: green is up and enabled, amber is disabled,
  red is down

Hypervisors whose compute host is in **no** aggregate are collected in a
default card called **unassigned**, which is always shown last.

Clicking an aggregate, or pressing Enter on it, lists its hypervisors in a
table below the cards. Columns are state, status (with the disabled reason),
host IP, availability zone, type, vCPU/RAM/disk usage, instance count and any
other aggregates the host is in. Clicking a row expands its full hypervisor
record, the nova-compute service record, CPU info and the instances running
on it.

Other details:

* Aggregates with more than five hypervisors get a filter box.
* Hosts listed in an aggregate that have no hypervisor record (often
  decommissioned nodes) are flagged in the table.
* The URL tracks the selection (`#agg-<id>`, `#agg-<id>--hv-<id>`), so a link
  can be shared.

Each page load makes three Nova calls: aggregates, hypervisors (detail, with
servers) and nova-compute services. Nova removed the usage fields from the
hypervisor API in microversion 2.88, so the tool requests hypervisors at the
highest microversion the cloud supports up to **2.87**. If the cloud only
offers 2.88 or later behaviour, the usage bars are hidden and a notice
explains why. Instance counts still come from the server lists.

`GET /aggregates/api/inventory` returns the raw inventory as JSON.
`GET /healthz` is a liveness check for the whole suite and lists the enabled
tools.

## Debugging OpenStack API calls

Set `OSVIZ_DEBUG=1` to log every HTTP request any tool makes to OpenStack.
That includes Keystone authentication, version discovery, every service
call, and connections that fail. You get one line per request, which cloud
it connected to, and a summary after each lookup:

```
INFO osviz.api: Connecting to cloud 'osviz' (region RegionOne, auth v3applicationcredential via https://keystone.example.com:5000/v3)
INFO osviz.api: POST https://keystone.example.com:5000/v3/auth/tokens -> 201 in 84 ms [req-9f1c…] (keystone.example.com:5000)
INFO osviz.api: GET https://octavia.example.com:9876/v2.0/lbaas/loadbalancers?vip_address=203.0.113.9 -> 200 in 31 ms [req-41ab…] (octavia.example.com:9876)
INFO osviz.api: GET https://neutron.example.com:9696/v2.0/floatingips?floating_ip_address=203.0.113.9 -> 200 in 22 ms [req-0c77…] (neutron.example.com:9696)
INFO osviz.api: GET https://octavia.example.com:9876/v2.0/octavia/amphorae?loadbalancer_id=… -> 403 in 12 ms [req-5d02…] (octavia.example.com:9876)
WARNING osviz.api: GET https://octavia.example.com:9876/v2.0/lbaas/listeners/… FAILED after 30004 ms: ConnectFailure: …
INFO osviz.api: Lookup 203.0.113.9: 1 load balancer(s), 10 API request(s), 412 ms in API, 655 ms total
INFO osviz.api: Lookup aggregates: 12 aggregate(s), 340 hypervisor(s), 3 API request(s), 920 ms in API, 1310 ms total
```

The value in brackets is the OpenStack request ID. Search for it in the
service logs to find the server side of a call. 5xx responses and failed
connections are logged at `WARNING`. All tools share one connection, so the
Keystone login appears once per gunicorn worker, not once per tool.

`OSVIZ_DEBUG=http` also turns on keystoneauth's wire logging, which records
every request as a `curl` command plus the full response headers and bodies.
Tokens appear only as SHA256 hashes and authentication requests are never
logged, but response bodies are. Use this mode only while troubleshooting.

Under systemd:

```bash
sudo systemctl edit osviz        # add: [Service]  Environment=OSVIZ_DEBUG=1
sudo systemctl restart osviz
journalctl -u osviz -f
```

## Troubleshooting

**`Auth plugin requires parameters which were not given: auth_url`**: this
comes from openstacksdk when it can't find a cloud configuration and falls
back to `OS_*` environment variables. The suite checks for this at startup,
on the portal page and on each lookup. It logs
`OpenStack configuration problem: …` with the exact cause, and the pages show
the same message. Usual causes:

* gunicorn was started without `OS_CLOUD`. For example, it was run by hand,
  or started by a unit that has no `Environment=` lines. Start it through
  `systemctl`, or export both variables before running gunicorn:
  `OS_CLOUD=osviz OS_CLIENT_CONFIG_FILE=/etc/osviz/clouds.yaml gunicorn …`
* `clouds.yaml` isn't readable by the service user. openstacksdk skips
  unreadable files without saying so. The error message lists the groups
  the process actually has. The unit runs with `Group=www-data` (for the
  socket), which replaces the user's own `osviz` group, so it needs
  `SupplementaryGroups=osviz` to read a `root:osviz` 0640 file.
  `sudo -u osviz cat …` keeps the user's normal group and can succeed when
  the service fails. Test the way the service runs instead:
  `sudo -u osviz -g www-data cat /etc/osviz/clouds.yaml`.
* `clouds.yaml` is in a home directory (`~/.config/openstack/`). The unit sets
  `ProtectHome=true`, which hides `/home` and `/root`, so use
  `/etc/osviz/clouds.yaml`.
* `OS_CLOUD` doesn't match the entry name under `clouds:`.

**A tool shows `403` / "Policy doesn't allow …"**: the shared credential lacks
that tool's permissions. The portal card lists what each tool needs.

## Limitations

* Matches are on the primary VIP and floating IPs. Octavia's
  `additional_vips` can't be used as a list filter, so they aren't matched.
* The aggregates page renders every hypervisor (and its instance list) in one
  response. On clouds with thousands of hypervisors the page gets large.
* Every lookup queries the APIs live, with no caching. A load balancer with
  many pools makes one members call per pool. Each member adds a Neutron
  port query and, for each distinct instance, a Nova server fetch, so pools
  with hundreds of members take noticeably longer.
