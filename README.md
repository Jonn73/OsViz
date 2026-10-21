# OpenStack Visualiser

A suite of read-only views of an OpenStack cloud: one Flask application,
served by one gunicorn service behind nginx, using one OpenStack
application credential. A portal page at `/` links to each tool:

| Path           | Tool                                                                      |
|----------------|---------------------------------------------------------------------------|
| `/`            | Portal: a card per tool, what each needs, and a warning if the credentials can't be found |
| `/octavia/`    | [Octavia load balancers](#octavia-load-balancers): look up a load balancer by IP or DNS name and draw its topology |
| `/aggregates/` | [Host aggregates](#host-aggregates): every Nova aggregate and its hypervisors |
| `/usage/`      | [Hypervisor usage](#hypervisor-usage): instances and vCPUs per hypervisor, oversubscription, instances by flavor |

Every page has the same navigation bar, which shows the cloud and region in
use. Pages are built from live OpenStack queries, so some take a while.
Following a link or submitting a form shows a **loading overlay** (spinner,
what it's doing, elapsed time, **Cancel**) if the next page hasn't arrived
within a quarter of a second. The hypervisor usage tool, whose collections
can take minutes, collects in the background and shows a page that updates
itself when the data is ready.

Contents:

* [Trying it with demo data](#trying-it-with-demo-data)
* [OpenStack credentials](#openstack-credentials): what the suite needs and
  how to create an application credential
* [Installing](#installing) with `deploy/install.sh`
* [Configuration](#configuration)
* The tools: [Octavia load balancers](#octavia-load-balancers),
  [Host aggregates](#host-aggregates), [Hypervisor usage](#hypervisor-usage)
* [Debugging OpenStack API calls](#debugging-openstack-api-calls),
  [Troubleshooting](#troubleshooting)
* [Development](#development) and [Adding a tool](#adding-a-tool)
* [Limitations](#limitations)

## Trying it with demo data

Every tool has built-in demo data, so you can look around without a cloud:

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt

OSVIZ_MOCK=1 flask --app wsgi run                      # demo data
OSVIZ_MOCK=1 OSVIZ_MOCK_DELAY=5 flask --app wsgi run   # demo data that takes 5 s, to see the loading screens
```

Open http://127.0.0.1:5000/ and try
http://127.0.0.1:5000/octavia/?q=203.0.113.25.

To point a local run at a real cloud, use any openstacksdk configuration,
e.g. `OS_CLOUD=mycloud flask --app wsgi run`.

## OpenStack credentials

The suite authenticates with a Keystone **application credential**. That's
an ID and secret created by a user for one project, carrying a chosen subset
of that user's roles. It's the right kind of credential for a service:

* no user password is stored on the server
* it can be limited to the roles the suite needs
* it can have an expiry date
* it can be revoked on its own, without affecting the user

### Which roles it needs

The suite only reads, but all tools share the one credential, so it needs
what the most demanding **enabled** tool needs. The portal shows the same
summary on each tool's card.

| Tool | Needs | Why |
|---|---|---|
| Host aggregates | `admin` | Listing aggregates, hypervisors and compute services is admin-only in Nova's default policy |
| Hypervisor usage | `admin` | Lists every server in every project, hypervisors, aggregates, Keystone projects and Placement inventories |
| Octavia load balancers | `reader` and `load-balancer_global_observer`, or `admin` | Reads Octavia, Neutron ports and floating IPs, and Nova servers. A plain `reader` only sees its own project's load balancers. Amphora details always need `admin`. |

So for the whole suite, create the credential with the **`admin`** role,
held on a project, usually the cloud's `admin` project. If you'd rather not
keep an admin credential on the server, either:

* enable only the Octavia tool (`--tools octavia` when installing) and use a
  credential with `reader` and `load-balancer_global_observer`, or
* give a dedicated read-only role the Nova rights through a policy override.
  The relevant rules include `os_compute_api:os-aggregates:index`,
  `os_compute_api:os-hypervisors:list-detail`,
  `os_compute_api:os-services:list` and
  `os_compute_api:servers:detail:get_all_tenants`, plus Placement and
  Keystone project listing for the usage tool. Check the rule names for your
  release with `oslopolicy-policy-generator --namespace nova`.

Create the credential as a **dedicated service user**, not as a person, if
you can. An application credential stops working when the user who created
it is disabled or deleted, or loses the roles it was given.

### Creating it with the openstack CLI

Log in as the user who will own the credential, scoped to the project that
holds the roles (e.g. `source admin-openrc.sh`, or `export OS_CLOUD=...` for
a password-based `clouds.yaml` entry). Then run:

```bash
openstack application credential create osviz \
    --role admin \
    --description "OpenStack Visualiser (read-only web views)" \
    --expiration 2027-10-31T00:00:00
```

For an Octavia-only install, replace `--role admin` with
`--role reader --role load-balancer_global_observer`.

The output includes an `id` and a `secret`. **Copy the secret now: it is
shown only once.** To choose the secret yourself, pass `--secret`.

Notes:

* You can only grant roles you hold yourself on the current project. Check
  them with `openstack role assignment list --user <you> --project <project> --names`.
* Leave the credential **restricted** (the default, so don't pass
  `--unrestricted`). A restricted credential can't create further
  credentials or trusts.
* Don't set `--access-rules`. They limit the credential to the API paths you
  list, and openstacksdk's API version discovery requests are likely to be
  refused.
* `--expiration` is optional, but a date reminds you to rotate it.

### Creating it in Horizon

1. Log in, and pick the project that holds the roles from the project menu.
2. Go to **Identity → Application Credentials** and click **Create
   Application Credential**.
3. Fill in:
   * **Name**: `osviz`
   * **Description**: optional
   * **Secret**: leave it empty to have one generated
   * **Expiration Date/Time**: optional
   * **Roles**: select `admin`, or `reader` and
     `load-balancer_global_observer` for Octavia only
   * **Access Rules**: leave empty
   * **Unrestricted**: leave unticked
4. Click **Create Application Credential**. The next dialog shows the ID and
   secret once, and has a **Download clouds.yaml** button. Download it.

### Writing clouds.yaml

The suite reads a `clouds.yaml` entry named `osviz` by default. Horizon's
download is in this format already; rename its entry to `osviz`, or pass
`--cloud <name>` when installing. Written by hand, it looks like this
(`deploy/clouds.yaml.example`):

```yaml
clouds:
  osviz:
    auth_type: v3applicationcredential
    auth:
      auth_url: https://keystone.example.com:5000/v3
      application_credential_id: "1c3e…"
      application_credential_secret: "…"
    region_name: RegionOne
    interface: public
    identity_api_version: 3
    # If the cloud's endpoints use a private CA:
    # cacert: /etc/osviz/ca.pem
```

Keep the file, and any CA file it names, outside home directories. The
service can't see `/home` or `/root`. The installer puts `clouds.yaml` in
`/etc/osviz/`.

### Checking it before installing

With `python-openstackclient` installed, check the credential can do what
the tools need:

```bash
export OS_CLIENT_CONFIG_FILE=./clouds.yaml OS_CLOUD=osviz
openstack token issue                              # authentication works
openstack loadbalancer list                        # Octavia tool
openstack aggregate list                           # aggregates and usage tools
openstack hypervisor list
openstack server list --all-projects --limit 1     # usage tool
openstack project list                             # usage tool (project names)
```

`openstack resource provider list` also checks Placement, but it needs the
`osc-placement` plugin.

### Rotating it

1. Create a new credential as above.
2. Re-run the installer with the new file:
   `sudo deploy/install.sh --clouds-yaml ./clouds.yaml`. It replaces
   `/etc/osviz/clouds.yaml`, checks it as the service user and restarts the
   service.
3. Delete the old credential: `openstack application credential delete <old-id>`.

## Installing

### Requirements

* Linux with systemd
* nginx
* Python 3.10 or newer, with `venv` (on Debian/Ubuntu, the `python3-venv` package)
* network access from the host to the cloud's Keystone, Nova, Placement,
  Neutron and Octavia endpoints
* an application credential in a `clouds.yaml` (see
  [OpenStack credentials](#openstack-credentials))

### With deploy/install.sh

Run the installer as root from a checkout of this repository:

```bash
sudo deploy/install.sh --server-name osviz.example.com --clouds-yaml ./clouds.yaml
```

Re-run it to deploy a new version. It's safe to repeat, and it:

1. checks the prerequisites and finds nginx's group (`www-data` or `nginx`)
2. creates the `osviz` system user
3. copies `wsgi.py`, `osviz` and **every tool package in `TOOL_MODULES`**
   into `/opt/osviz` (root-owned, read-only to the service), then creates or
   updates the virtualenv
4. installs `/etc/osviz/clouds.yaml` (`root:osviz`, `0640`) from
   `--clouds-yaml`. An existing file is kept, and if there's none it installs
   a placeholder and warns you to fill it in.
5. checks the credentials **as the service will read them**, as user `osviz`
   with the service's groups, and reports any configuration problem
6. installs `/etc/systemd/system/osviz.service` with your options filled in,
   then enables and restarts it
7. installs the nginx site (`sites-available` + `sites-enabled` on
   Debian/Ubuntu, `conf.d` elsewhere), then runs `nginx -t` and reloads nginx.
   An existing site file that differs, e.g. because you added access rules,
   is **kept**. `--force-nginx` replaces it after saving a timestamped backup.
8. checks `/healthz`, first on gunicorn's socket and then through nginx, and
   ends with a summary of any warnings

| Option | Purpose |
|---|---|
| `--server-name NAME` | nginx `server_name` (default: this host's FQDN) |
| `--clouds-yaml FILE` | install FILE as `/etc/osviz/clouds.yaml` |
| `--cloud NAME` | `clouds.yaml` entry to use (default `osviz`) |
| `--horizon-url URL` | link resources to Horizon (`OSVIZ_HORIZON_URL`) |
| `--tools LIST` | enable only these tools, e.g. `octavia,usage` (`OSVIZ_TOOLS`) |
| `--prefix DIR` | install directory (default `/opt/osviz`) |
| `--nginx-group GROUP` | group nginx runs as (default: detected) |
| `--python PYTHON` | interpreter for the virtualenv |
| `--force-nginx` | replace a locally edited nginx site (keeps a backup) |
| `--skip-nginx`, `--skip-venv`, `--no-start` | leave that part alone |
| `--dry-run` | print what would be done, change nothing |
| `--destdir DIR` | write the files under DIR only (no users, systemctl or nginx), for packaging or review |

The installer rewrites the systemd unit on every run. Put local settings in
a drop-in instead (`systemctl edit osviz`), which it leaves alone.

**Restrict who can reach the site.** It shows internal addresses and
topology, and holds a credential that may be an admin one. Use the
`allow`/`deny` or `auth_basic` lines in the nginx site, or put the site
behind your SSO proxy.

### Manual install

These are the steps the installer automates:

```bash
sudo useradd --system --home-dir /opt/osviz --shell /usr/sbin/nologin osviz
sudo mkdir -p /opt/osviz /etc/osviz
sudo cp -r wsgi.py osviz octavia_viz aggregate_viz usage_viz requirements.txt /opt/osviz/
sudo python3 -m venv /opt/osviz/venv
sudo /opt/osviz/venv/bin/pip install -r /opt/osviz/requirements.txt

sudo install -m 0640 -o root -g osviz ./clouds.yaml /etc/osviz/clouds.yaml

sudo cp deploy/osviz.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now osviz

sudo cp deploy/nginx-osviz.conf /etc/nginx/sites-available/osviz   # set server_name
sudo ln -s /etc/nginx/sites-available/osviz /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

curl -s http://localhost/healthz -H 'Host: osviz.example.com'
# {"status":"ok","tools":["octavia","aggregates","usage"]}
```

Copy `osviz` and **every package listed in `TOOL_MODULES`**
(`osviz/tools.py`). A missing one stops the service from starting, with
`ModuleNotFoundError`. To leave a tool out, set `OSVIZ_TOOLS` instead.

### How the deployment fits together

* **gunicorn** runs as user `osviz` and listens on
  `/run/osviz/gunicorn.sock`. The unit's `Group=www-data` makes nginx able to
  use the socket. Because that replaces the user's own group,
  `SupplementaryGroups=osviz` keeps `/etc/osviz/clouds.yaml` (`root:osviz`,
  `0640`) readable.
* **nginx** proxies the whole site, static files included, to that socket.
  Flask serves static files with a one-hour cache header, so new tools need
  no nginx change. The site file also shows how to serve the suite under a
  sub-path of another site (`X-Forwarded-Prefix`).
* **Cache:** `CacheDirectory=osviz` with `CacheDirectoryMode=0700` creates
  `/var/cache/osviz`, owned by `osviz`, for the usage tool's collected data.
  It stays writable despite `ProtectSystem=strict`.
* **Timeouts:** gunicorn's `--timeout 300` matches nginx's
  `proxy_read_timeout 300s`. That's headroom for slow requests such as a big
  load balancer lookup. The usage tool's long collections run in the
  background, so no request waits for them. If you change one timeout,
  change the other.
* **Hardening:** `ProtectSystem=strict`, `ProtectHome=true`, `PrivateTmp=true`
  and `NoNewPrivileges=true` confine the service.

## Configuration

Set these in the systemd unit (or a drop-in), or in the environment for
local runs:

| Variable                | Purpose                                             |
|-------------------------|-----------------------------------------------------|
| `OS_CLOUD`, `OS_*`      | Standard openstacksdk settings                      |
| `OS_CLIENT_CONFIG_FILE` | Path to `clouds.yaml`                               |
| `OSVIZ_CLOUD`           | Cloud name. Overrides `OS_CLOUD`                    |
| `OSVIZ_REGION`          | Region name                                         |
| `OSVIZ_TOOLS`           | Comma-separated tools to enable, e.g. `octavia` (default: all) |
| `OSVIZ_HORIZON_URL`     | Horizon base URL, e.g. `https://horizon.example.com/dashboard`; links resources to Horizon |
| `OSVIZ_USAGE_CACHE_MINUTES` | How long the usage tool reuses collected data (default 15; `0` = until refreshed) |
| `OSVIZ_CACHE_DIR`       | Where the usage cache lives (default: systemd `CacheDirectory`, else `~/.cache/osviz`) |
| `OSVIZ_DEBUG`           | `1` logs every OpenStack API request; `http` also logs headers and bodies |
| `OSVIZ_MOCK`            | `1` serves built-in demo data in every tool         |
| `OSVIZ_MOCK_DELAY`      | Seconds the demo data takes to "query OpenStack" (default 0) |

`GET /healthz` returns `{"status": "ok", "tools": [...]}` with the enabled
tools.

## Octavia load balancers

Served at `/octavia/`. Enter a VIP, floating IP or DNS name and the tool draws
the load balancer's topology from top to bottom:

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

* All pools sit on one level. Each pool card shows a coloured dot per member
  and a **Members (n)** link. Clicking the pool shows its health monitor and
  members in the tier below, and several pools can be open at once.
  **Show all members** and **Hide all members** open or close every pool.
* Cards show operating and provisioning status in colour. Their links open a
  **floating details panel** with a tab per section. Drag it by its header,
  resize it from its corner, and close it with × or Esc. Its URL (e.g.
  `#member-<id>--instance`) can be shared.
* Lines show the relationships. Solid lines go to default pools and members,
  dashed blue lines are L7 `REDIRECT_TO_POOL` policies, and dotted lines go to
  health monitors and to pools that no listener uses. Hovering over a card
  highlights its connections.

| Card           | Detail sections                                        |
|----------------|--------------------------------------------------------|
| Load balancer  | Details, Statistics, Floating IPs, Amphorae            |
| Listener       | Details, Statistics, L7 policies (with their rules)    |
| Pool           | Details (algorithm, session persistence, TLS…)        |
| Health monitor | Details                                                |
| Member         | Details, Instance, Instance details, Port, plus a Horizon link if `OSVIZ_HORIZON_URL` is set |

How a lookup works:

1. The input must be an IP address or a valid DNS name. Names are resolved,
   and every IPv4 and IPv6 address is tried.
2. Each address is matched against load balancer VIPs. If nothing matches, it
   is looked up as a Neutron floating IP, and the load balancer on that
   floating IP's port is used.
3. The listeners, L7 policies and rules, pools, health monitors and members
   are fetched, and statistics, floating IPs and amphorae too where the
   credential allows. A refused optional call becomes a warning on the page.
4. For each member, the Neutron port with its address is found, narrowed by
   the member's `subnet_id`, or preferring the VIP network. If the port
   belongs to an instance, the Nova server is fetched. Members outside
   OpenStack get a note explaining why there's no instance. `user_data` and
   `adminPass` are never shown.

`GET /octavia/api/lookup?q=<ip-or-name>` returns the same data as JSON.

## Host aggregates

Served at `/aggregates/`. Every host aggregate is shown as a card with:

* its availability zone, hosts, and hypervisors up
* vCPU and RAM usage summed over its hypervisors
* its metadata (e.g. `ssd=true`)
* a status dot per hypervisor: green is up and enabled, amber is disabled,
  red is down

Cards are ordered by number of hypervisors, largest first. Hypervisors whose
host is in **no** aggregate are collected in a grey **unassigned** card,
which is always last.

* Clicking an aggregate lists its hypervisors below the cards: state, status
  (with the disabled reason), host IP, zone, type, vCPU/RAM/disk usage,
  instance count and any other aggregates the host is in. Clicking a row
  shows the full hypervisor record, the compute service, CPU info and the
  instances on it.
* **Hypervisors in more than one aggregate** lists every host that belongs
  to several aggregates. Each aggregate name opens that aggregate at that
  hypervisor.
* Lists of more than five hypervisors get a filter box. Hosts in an
  aggregate with no hypervisor record are flagged. The URL tracks the
  selection.

Each page load makes three Nova calls. Hypervisors are requested at
microversion 2.87 or below, because Nova removed the usage fields in 2.88.
If the cloud can't provide them, the usage bars are hidden and a notice
explains why.

`GET /aggregates/api/inventory` returns the raw data as JSON.

## Hypervisor usage

Served at `/usage/`, with three views:

* **By aggregate**: every aggregate's hypervisor, instance and vCPU totals,
  with a page per aggregate. That page lists its hypervisors; expand one to
  see its instances (flavor, vCPUs, RAM, disk, project). The list sorts by
  name, instance count or vCPUs used. Hypervisors with more vCPUs allocated
  than their Placement limit, (physical vCPUs − reserved) ×
  `cpu_allocation_ratio`, are **shaded red**. Hypervisors in no aggregate are
  grouped as a grey **unassigned** row.
* **By flavor**: flavors grouped by type (names are `<type>.<size>`), with
  sizes in vCPU order and a page per type. Each size expands to its
  instances, with sorting on any column and a state filter. Each instance's
  **hypervisor is a link** that opens a floating frame with that
  hypervisor's details:
  * its state, aggregates, vCPUs against its limit, and RAM and disk allocated
  * a flavour summary
  * every instance on it

  Drag the frame by its header, resize it from its corner, and close it with
  × or Esc. **Open as page ↗** shows the same details at
  `/usage/hypervisors/<name>`.
* **Not on a hypervisor**: instances with no hypervisor, e.g. never
  scheduled or shelved-offloaded, grouped by state.

Collecting the data lists every server in the cloud, which can take minutes.
It runs **in the background**, and the result is cached for 15 minutes
(`OSVIZ_USAGE_CACHE_MINUTES`):

* With fresh data, pages load immediately.
* Otherwise, any usage page, or **Refresh now**, starts a collection and shows
  **Collecting usage data** with an elapsed timer. That page opens the page
  you asked for when the data is ready. You can leave it: the collection
  carries on.
* If a collection fails, e.g. on a policy error, the page shows the error and
  a **Try again** button.

The cache in `/var/cache/osviz` is shared by all gunicorn workers and kept
across restarts. Only one worker collects at a time, and the others report
its progress. The header shows how old the data is. Problems found while
collecting, such as a hypervisor with no Placement resource provider, are
listed under "warnings while collecting".

## Debugging OpenStack API calls

Set `OSVIZ_DEBUG=1` to log every HTTP request the suite makes to OpenStack,
including authentication, version discovery and failed connections, with a
summary after each lookup:

```bash
sudo systemctl edit osviz        # add: [Service]  Environment=OSVIZ_DEBUG=1
sudo systemctl restart osviz
journalctl -u osviz -f
```

```
INFO osviz.api: Connecting to cloud 'osviz' (region RegionOne, auth v3applicationcredential via https://keystone.example.com:5000/v3)
INFO osviz.api: POST https://keystone.example.com:5000/v3/auth/tokens -> 201 in 84 ms [req-9f1c…] (keystone.example.com:5000)
INFO osviz.api: GET https://octavia.example.com:9876/v2.0/lbaas/loadbalancers?vip_address=203.0.113.9 -> 200 in 31 ms [req-41ab…] (octavia.example.com:9876)
INFO osviz.api: GET https://octavia.example.com:9876/v2.0/octavia/amphorae?loadbalancer_id=… -> 403 in 12 ms [req-5d02…] (octavia.example.com:9876)
WARNING osviz.api: GET https://octavia.example.com:9876/v2.0/lbaas/listeners/… FAILED after 30004 ms: ConnectFailure: …
INFO osviz.api: Lookup 203.0.113.9: 1 load balancer(s), 10 API request(s), 412 ms in API, 655 ms total
```

The value in brackets is the OpenStack request ID. Search for it in the
service's own logs to see the server side of a call. 5xx responses and failed
connections are logged at `WARNING`.

`OSVIZ_DEBUG=http` also logs every request as a `curl` command with full
response headers and bodies. Tokens appear only as SHA256 hashes and
authentication requests are never logged, but response bodies are, so use it
only while troubleshooting.

## Troubleshooting

**`OpenStack configuration problem: …`** (logged at startup, shown on the
portal and the tools). openstacksdk couldn't find usable credentials; left to
itself it would only report "Auth plugin requires parameters which were not
given: auth_url". The message names the cause:

* **no cloud selected**: the service was started without `OS_CLOUD`, e.g.
  gunicorn was run by hand. Start it with `systemctl`.
* **cloud '…' not found**: `OS_CLOUD` doesn't match the entry under `clouds:`.
  Re-run the installer with `--cloud <name>`.
* **… is not readable by user 'osviz' (groups: …)**: fix the file to
  `root:osviz`, `0640`. Test it the way the service reads it:
  `sudo -u osviz -g www-data cat /etc/osviz/clouds.yaml`. Plain
  `sudo -u osviz` uses different groups and can succeed when the service
  can't.
* **no readable clouds.yaml**: the file is missing, or in a home directory,
  which the service can't see. Use `/etc/osviz/clouds.yaml`.

The installer runs the same check as the service user and prints the result.

**`Usage cache directory … can't be used by user 'osviz'`**: the usage tool
can't write its cache, so each worker keeps its own copy in memory. The tool
still works, but slower. The cache must be **owned by `osviz`**, mode
`0700`. The unit's `CacheDirectory=osviz` creates `/var/cache/osviz` that way
on every start, so this usually means the service is running without that
unit (e.g. gunicorn started by hand). Re-run the installer or start the
service with `systemctl`. For another location, run
`sudo install -d -o osviz -g osviz -m 0700 /path` and set
`OSVIZ_CACHE_DIR=/path`. Under `ProtectSystem=strict`, also add the path to
`ReadWritePaths=`. Don't make it group- or world-writable.

**A tool shows `403` / "Policy doesn't allow …"**: the credential lacks that
tool's roles. See [Which roles it needs](#which-roles-it-needs), or disable the
tool with `--tools`.

**The site returns 502**: gunicorn isn't answering. See
`journalctl -u osviz -n 50`. On SELinux systems, nginx may be denied the
socket; check `ausearch -m avc -c nginx`.

## Development

```
wsgi.py                     gunicorn entry point (with ProxyFix)
osviz/__init__.py           create_app(): portal, shared connection, mounts each tool
osviz/tools.py              the tool registry (TOOL_MODULES) and the Tool record
osviz/client.py             shared lazy SDK connection, clouds.yaml checks, Backend base
osviz/apilog.py             debug logging of OpenStack API requests
osviz/display.py            shared value formatting
osviz/templates/osviz/      portal page and the navigation bar included by every page
osviz/static/               colour tokens, navigation, portal and loading-overlay styles; loading.js
octavia_viz/                Octavia tool: resolve, backend, viewmodel, mock, templates, static
aggregate_viz/              aggregates tool: backend, viewmodel, mock, templates, static
usage_viz/                  usage tool: model, backend (background collection, file cache), mock, templates, static
deploy/                     install.sh, systemd unit, nginx site, clouds.yaml example
tests/                      pytest suite (demo data and fake SDK connections; no cloud needed)
```

```bash
pip install -r requirements.txt pytest
pytest
```

## Adding a tool

1. Create a package, e.g. `network_viz/`, with:
   * `blueprint(backend)`, returning a Flask `Blueprint` named after the slug,
     with `template_folder="templates"` and `static_folder="static"`. Put its
     templates in `templates/<slug>/` so names can't collide.
   * a backend class subclassing `osviz.client.Backend`. Use `self.conn` for
     the shared SDK connection and `self.timed(...)` for debug summaries.
   * a `MockBackend` with demo data, for `OSVIZ_MOCK=1` and the tests.
   * `TOOL = osviz.tools.Tool(slug=..., title=..., nav=..., description=...,
     needs=..., make_backend=..., make_mock=..., blueprint=..., loading=...)`.
2. Add the package name to `TOOL_MODULES` in `osviz/tools.py`.
3. In its templates, include `osviz/_nav.html` at the top of `<body>` and load
   `url_for('static', filename='osviz.css')` before the tool's own CSS.
4. Re-run `sudo deploy/install.sh`. The tool appears on the portal, in the
   navigation bar at `/<slug>/` and in `/healthz`. nginx needs no change.

## Limitations

* The Octavia tool matches the primary VIP and floating IPs. Octavia's
  `additional_vips` can't be used as a list filter, so they aren't matched.
* The Octavia and aggregates tools query the APIs live, with no caching. A
  large load balancer makes one Neutron query per member, and one Nova query
  per distinct instance.
* The aggregates page renders every hypervisor, with its instance list, in
  one response, so it gets large on clouds with thousands of hypervisors.
