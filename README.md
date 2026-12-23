# OpenStack Visualiser

A suite of read-only views of an OpenStack cloud: one Flask application,
served by one gunicorn service behind nginx, using one OpenStack
application credential. A portal page at `/` links to each tool:

| Path           | Tool                                                                      |
|----------------|---------------------------------------------------------------------------|
| `/`            | Portal: a card per tool, and a warning if the credentials can't be found |
| `/octavia/`    | [Octavia Visualisation](#octavia-visualisation): look up a load balancer by IP or DNS name and draw its topology |
| `/aggregates/` | [Aggregate Capacity](#aggregate-capacity): every Nova aggregate and its hypervisors |
| `/flavors/`    | [Flavours](#flavours): flavours grouped by type and size, compared by vCPUs, RAM and disk, with the hypervisors each can use |
| `/usage/`      | [Hypervisor usage](#hypervisor-usage): instances and vCPUs per hypervisor, oversubscription, instances by flavor |
| `/resources/`  | [Resource Inventory](#resource-inventory): the Placement inventory of every hypervisor in a grid sorted by name, with a filter |
| `/instance/`   | [Instance Network Visualisation](#instance-network-visualisation): look up an instance by ID or name and draw its networks, routers, security groups, volumes and hypervisor |
| `/address/`    | [Instance Search](#instance-search): find the instance(s) behind an IP address or host name, or whose names match a regular expression, with owner and project |
| `/baremetal/`  | [Bare Metal](#bare-metal): every Ironic node, and a card per node with the real hardware, its BMC (with a link to its web interface), state, instance and switch cabling |
| `/migrations/` | [Migration Status](#migration-status): the last 24 hours of migrations, refreshing every 30 seconds |
| `/networks/`   | [Provider Network Commands](#provider-network-commands): write the `openstack` commands that create a VLAN provider network, its subnet and RBAC sharing with chosen projects (nothing is created) |
| `/logs/`       | [Log search](#log-search): search the cloud's logs in OpenSearch by hypervisor or control node, program, regular expression and time range |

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
* The tools: [Octavia Visualisation](#octavia-visualisation),
  [Aggregate Capacity](#aggregate-capacity), [Flavours](#flavours), [Hypervisor usage](#hypervisor-usage),
  [Resource Inventory](#resource-inventory),
  [Instance Network Visualisation](#instance-network-visualisation), [Instance Search](#instance-search),
  [Bare Metal](#bare-metal), [Log search](#log-search),
  [Migration Status](#migration-status),
  [Provider Network Commands](#provider-network-commands), and the
  [instance console](#instance-console) they all link to
* [Debugging OpenStack API calls](#debugging-openstack-api-calls),
  [Troubleshooting](#troubleshooting)
* [Development](#development) and [Adding a tool](#adding-a-tool)
* [Limitations](#limitations)
* [Licence](#licence)

## Trying it with demo data

Every tool has built-in demo data, so you can look around without a cloud:

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt

OSVIZ_MOCK=1 flask --app wsgi run                      # demo data
OSVIZ_MOCK=1 OSVIZ_MOCK_DELAY=5 flask --app wsgi run   # demo data that takes 5 s, to see the loading screens
```

Open http://127.0.0.1:5000/ and try
http://127.0.0.1:5000/octavia/?q=203.0.113.25 and
http://127.0.0.1:5000/instance/?q=web-01 (or `?q=app`, a name two demo
instances share), http://127.0.0.1:5000/address/?q=203.0.113.40 (or `?q=10.20.0.8`,
an address two demo instances have), http://127.0.0.1:5000/baremetal/node/bm-node-01,
http://127.0.0.1:5000/logs/?host=ctl-01&program=nova*&q=No+valid+host
and http://127.0.0.1:5000/migrations/.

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

The suite only reads, except that the [instance console](#instance-console)
opens interactive VNC consoles. All tools share the one credential, so it
needs what the most demanding **enabled** tool needs.

| Tool | Needs | Why |
|---|---|---|
| Aggregate Capacity | `admin` | Listing aggregates, hypervisors and compute services is admin-only in Nova's default policy |
| Flavours | `admin` | Private flavours, their project access, aggregates and hypervisors are admin-only in Nova's default policy, and project names come from Keystone (IDs only if it refuses). Listing every project's instances (for the counts) needs `admin` too. Without `admin` it shows the public flavours, with no eligible hypervisors |
| Hypervisor usage | `admin` | Lists every server in every project, hypervisors, aggregates, Keystone projects and Placement inventories |
| Resource Inventory | `admin` | Reads every Placement resource provider with its inventories and usages (admin-only in Placement's default policy), and Nova hypervisors for their state; each host's instance list needs Nova admin (all projects), and Glance read for image names |
| Instance Network Visualisation | `reader`, or `admin` for every project | Reads the instance, its ports, networks, subnets, routers, security groups, floating IPs and volumes. A project `reader` only finds its own project's instances, and sees no hypervisor, L3 or DHCP agents, or port bindings (the nodes running routers and DHCP), which are admin-only. |
| Instance Search | `admin` | Searches Neutron ports and floating IPs and Nova servers in every project; a project `reader` only finds its own project's instances. Owner (user) and project names come from Keystone and are left blank if it refuses. **Include deleted** needs `admin` (Nova lists deleted instances only to admins); without it a note says they weren't searched. |
| Bare Metal | `admin` | Ironic shows nodes to admins. With Ironic's newer secure-RBAC policy, a project-scoped `admin` may see only the nodes its project owns or leases, so seeing every node may need a system-scoped reader or the legacy policy. Inspection data from ironic-inspector needs its admin. The instance on a node, its Neutron ports and project name come from Nova, Neutron and Keystone. The instance tool also reads an instance's Ironic node (a warning if refused). |
| Migration Status | `admin` | Listing migrations (`os-migrations`) is admin-only in Nova's default policy; instance names need reading servers in every project |
| Log search | `admin` for host suggestions | Suggests hosts from Nova compute services, Neutron agents and Cinder services, which are admin-only by default. Without them the host box still works, with no suggestions. The logs themselves are read with OpenSearch's own [settings](#settings) (and [credentials](#opensearch-credentials), if it needs any). |
| Provider Network Commands | `admin` | Lists Keystone projects (to choose from) and every Neutron network with its provider attributes (admin-only), subnet and RBAC policy, to modify a network already on the VLAN and warn about a name or prefix in use. Without them it still writes the commands to create one, with project IDs typed into the URL and no checks. It never creates anything; whoever runs the commands needs Neutron `admin` |
| [Instance console](#instance-console) (every tool) | the instance's project `member`, or `admin` | Nova's default policy lets project members and admins read an instance's console log and open its VNC console; with a `reader` credential the console page shows the error |
| Octavia Visualisation | `reader` and `load-balancer_global_observer`, or `admin` | Reads Octavia, Neutron ports and floating IPs, and Nova servers. A plain `reader` only sees its own project's load balancers. Amphora details always need `admin`. |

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
  Keystone project listing for the usage tool. The instance tool's agent
  nodes also need Neutron's `get_dhcp-agents`, `get_l3-agents` and
  `get_port:binding:host_id`. Check the rule names for your release with
  `oslopolicy-policy-generator --namespace nova` (and `--namespace neutron`).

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
openstack network agent list                       # instance tool (L3 and DHCP nodes)
openstack volume list --all-projects --limit 1     # instance tool
```

`openstack resource provider list` also checks Placement (the usage and
resource inventory tools), but it needs the `osc-placement` plugin.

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
* nginx, and `openssl` (for a temporary certificate until you have a real one)
* Python 3.10 or newer, with `venv` (on Debian/Ubuntu, the `python3-venv` package)
* network access from the host to the cloud's Keystone, Nova, Placement,
  Neutron and Octavia endpoints
* an application credential in a `clouds.yaml` (see
  [OpenStack credentials](#openstack-credentials))
* for the log search tool, network access to the OpenSearch REST API (and
  [OpenSearch credentials](#opensearch-credentials), if it needs any)
* optionally, for the hypervisors' [kernel versions](#kernel-versions-over-snmp),
  an SNMP agent on each hypervisor reachable on UDP port 161, and its
  SNMPv2c read community
* optionally, for an [Okta sign-in](#okta-sign-in), the
  [oauth2-proxy](https://github.com/oauth2-proxy/oauth2-proxy) binary and an
  Okta OIDC app

### With deploy/install.sh

Run the installer as root from a checkout of this repository:

```bash
sudo deploy/install.sh --server-name osviz.example.com --clouds-yaml ./clouds.yaml \
    --opensearch-config ./opensearch.yaml --snmp-config ./snmp.yaml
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
5. installs `/etc/osviz/opensearch.yaml` (`root:osviz`, `0640`) from
   `--opensearch-config` in the same way, warning about a placeholder only
   when the log search tool is enabled, and `/etc/osviz/snmp.yaml` from
   `--snmp-config` (the example leaves SNMP off, so there's no warning)
6. checks the credentials **as the service will read them**, as user `osviz`
   with the service's groups, and reports any configuration problem
7. installs `/etc/systemd/system/osviz.service` with your options filled in,
   then enables and restarts it
8. sets up the [TLS certificate](#https-and-certificates) in
   `/etc/osviz/tls/` and the ACME webroot `/var/www/letsencrypt`
9. with `--okta-config` (or an `/etc/osviz/okta.yaml` from an earlier run), sets
   up the [Okta sign-in](#okta-sign-in): oauth2-proxy's configuration and
   service, and the nginx snippets the site includes
10. installs the nginx site (`sites-available` + `sites-enabled` on
   Debian/Ubuntu, `conf.d` elsewhere), then runs `nginx -t` and reloads nginx.
   It serves HTTPS on port 443; port 80 redirects to it, except for ACME
   challenges. A site the installer wrote earlier (any shipped version, with
   any server name) is updated, keeping a timestamped backup. A site you edited,
   e.g. to add access rules, is **kept**, with a warning; `--force-nginx`
   replaces it after saving a backup. `sites-enabled/osviz` must be a link to
   the site: an unedited copy there is replaced with the link, and an edited
   one is kept with a warning, since nginx would go on serving it.
11. checks `/healthz`, first on gunicorn's socket and then through nginx over
   HTTPS (and that port 80 redirects), with Okta also oauth2-proxy and that a
   page redirects to Okta, and ends with a summary of any warnings

| Option | Purpose |
|---|---|
| `--server-name NAME` | nginx `server_name` (default: this host's FQDN) |
| `--clouds-yaml FILE` | install FILE as `/etc/osviz/clouds.yaml` |
| `--cloud NAME` | `clouds.yaml` entry to use (default `osviz`) |
| `--opensearch-config FILE` | install FILE as `/etc/osviz/opensearch.yaml` (the log search tool's settings) |
| `--snmp-config FILE` | install FILE as `/etc/osviz/snmp.yaml` (the SNMP community for [kernel versions](#kernel-versions-over-snmp)) |
| `--settings FILE` | install FILE as `/etc/osviz/osviz.yaml` (the [settings file](#settings-file), e.g. the network tool's DNS servers) |
| `--okta-config FILE` | require an [Okta sign-in](#okta-sign-in), with oauth2-proxy settings from FILE (see `deploy/okta.yaml.example`) |
| `--oauth2-proxy PATH` | the oauth2-proxy binary (default: on `PATH`, else `/usr/local/bin/oauth2-proxy`) |
| `--no-okta` | turn the Okta sign-in off again |
| `--tls-cert FILE`, `--tls-key FILE` | the HTTPS certificate (full chain) and key, if not from Let's Encrypt |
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
`allow`/`deny` or `auth_basic` lines in the nginx site, require an
[Okta sign-in](#okta-sign-in), or put the site behind your SSO proxy.

### Okta sign-in

With `--okta-config`, the installer puts the suite behind an Okta sign-in.
nginx asks [oauth2-proxy](https://github.com/oauth2-proxy/oauth2-proxy) about
every request (`auth_request`), and oauth2-proxy runs the OpenID Connect
sign-in with Okta and keeps the session in a cookie. [OKTA.md](OKTA.md)
explains the setup in full; the installer does steps 3 to 5 of it.

1. Create the Okta app (OKTA.md, step 1). Its sign-in redirect URI is
   `https://<server name>/oauth2/callback`; to sign in from the Okta
   dashboard's tile, its Initiate login URI is `https://<server name>/oauth2/start`
   (not the callback, which oauth2-proxy would answer with a 500; the installed
   nginx snippet redirects that case to `/oauth2/start`).
2. Install the oauth2-proxy binary (OKTA.md, step 2), at
   `/usr/local/bin/oauth2-proxy` or anywhere on `PATH` (else pass
   `--oauth2-proxy PATH`). The installer doesn't download it.
3. Copy `deploy/okta.yaml.example`. In `issuer_url`, replace the placeholder
   domain `REPLACE_ME.okta.com` with your Okta domain (the host name of your Okta
   sign-in page, e.g. `acme.okta.com`), keeping `/oauth2/default` unless you use
   the org authorisation server. Fill in `client_id`, `client_secret` and
   `cookie_secret` (`openssl rand -base64 32 | tr -- '+/' '-_'`),
   and review the optional settings: `email_domains`, `allowed_groups`,
   `scope`, `cookie_expire`/`cookie_refresh`, `logout_url`, `redirect_url`,
   `listen`, and `extra` for any other oauth2-proxy setting.
4. Run the installer with it:

   ```bash
   sudo deploy/install.sh --server-name osviz.example.com --okta-config ./okta.yaml
   ```

The installer then:

* checks the file and refuses it, changing nothing, if a placeholder or
  invalid value is left, or a setting is unknown
* installs it as `/etc/osviz/okta.yaml` (`root`, `0600`; kept on later runs,
  so Okta stays on) and renders `/etc/osviz/oauth2-proxy.cfg` from it
* installs and (re)starts `osviz-oauth2-proxy.service`, which runs oauth2-proxy
  as a transient user and receives the configuration as a systemd credential
* installs `/etc/nginx/osviz-okta.conf` (the `/oauth2/` locations, and an
  open `/healthz` for monitoring) and `/etc/nginx/osviz-okta-auth.conf` (the
  sign-in check), and turns on the site's two `include` lines for them

If you set up oauth2-proxy by hand before (OKTA.md's `oauth2-proxy.service`
and `/etc/oauth2-proxy/osviz.cfg`), stop it first with `sudo systemctl disable
--now oauth2-proxy`. It listens on the same `127.0.0.1:4180` with its own
settings, so it would keep answering and the sign-in would still go to its Okta
(the installer warns, and its health check reports a sign-in going to a domain
other than `issuer_url`'s). Also re-run with `--force-nginx` if you added
OKTA.md's locations to the site by hand.

To change a setting, edit `/etc/osviz/okta.yaml` (or pass a new file) and
re-run the installer. `--no-okta` stops and removes oauth2-proxy and the
snippets, turns the includes off, and keeps the settings as
`/etc/osviz/okta.yaml.disabled`. If you edited the nginx site, the installer
keeps it and warns when the Okta includes are missing from it, because the
sign-in then isn't enforced. Copy the two `include` lines from
`deploy/nginx-osviz.conf` into it.

Sign out at `/oauth2/sign_out`. A `Strict-Transport-Security` header set in
the server block must be repeated in `location /`, because the sign-in check
adds a header there (`add_header` isn't inherited then).

### HTTPS and certificates

nginx serves the suite on **port 443** only. Port 80 answers ACME HTTP-01
challenges (`/.well-known/acme-challenge/`, from `/var/www/letsencrypt`) and
redirects everything else to `https://`. The site reads its certificate from
`/etc/osviz/tls/fullchain.pem` and `privkey.pem`, which the installer links
to the real files. On each run it uses, in order:

1. `--tls-cert FILE --tls-key FILE`, e.g. a certificate from your own CA
2. `/etc/letsencrypt/live/<server name>/`, once certbot has issued one
3. the certificate it linked or made before
4. otherwise a **temporary self-signed** certificate (30 days), so that
   nginx can start and answer the ACME challenge. Browsers warn about it, and
   the installer warns you too.

To replace the temporary certificate with one from Let's Encrypt (or any
ACME CA that can reach the site on port 80), once the installer has run:

```bash
sudo certbot certonly --webroot -w /var/www/letsencrypt -d osviz.example.com \
    --deploy-hook 'systemctl reload nginx'
sudo deploy/install.sh --server-name osviz.example.com    # links /etc/osviz/tls to it
```

certbot renews it automatically; the links follow its `live/` files and the
deploy hook reloads nginx. For an internal ACME server, add `--server
<directory URL>` to the certbot command. Once HTTPS works, you can enable the
commented `Strict-Transport-Security` header in the site.

A site from before HTTPS that you edited is kept, and the installer warns that
it doesn't serve HTTPS. Re-run with `--force-nginx` to replace it, then add your
access rules again (they now go in the `listen 443` server block).

### Manual install

These are the steps the installer automates:

```bash
sudo useradd --system --home-dir /opt/osviz --shell /usr/sbin/nologin osviz
sudo mkdir -p /opt/osviz /etc/osviz
sudo cp -r wsgi.py osviz octavia_viz aggregate_viz usage_viz instance_viz address_viz baremetal_viz logs_viz migration_viz requirements.txt /opt/osviz/
sudo python3 -m venv /opt/osviz/venv
sudo /opt/osviz/venv/bin/pip install -r /opt/osviz/requirements.txt

sudo install -m 0640 -o root -g osviz ./clouds.yaml /etc/osviz/clouds.yaml
sudo install -m 0640 -o root -g osviz ./opensearch.yaml /etc/osviz/opensearch.yaml

sudo cp deploy/osviz.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now osviz

sudo mkdir -p /var/www/letsencrypt /etc/osviz/tls
sudo ln -s /etc/letsencrypt/live/osviz.example.com/fullchain.pem /etc/osviz/tls/fullchain.pem  # or your own
sudo ln -s /etc/letsencrypt/live/osviz.example.com/privkey.pem /etc/osviz/tls/privkey.pem
sudo cp deploy/nginx-osviz.conf /etc/nginx/sites-available/osviz   # set both server_name lines
sudo ln -s /etc/nginx/sites-available/osviz /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

curl -sk https://localhost/healthz -H 'Host: osviz.example.com'
# {"status":"ok","tools":["octavia","aggregates","usage","instance","address","baremetal","logs","migrations"]}
```

Copy `osviz` and **every package listed in `TOOL_MODULES`**
(`osviz/tools.py`). A missing one stops the service from starting, with
`ModuleNotFoundError`. To leave a tool out, set `OSVIZ_TOOLS` instead.

### How the deployment fits together

* **gunicorn** runs as user `osviz` and listens on
  `/run/osviz/gunicorn.sock`. The unit's `Group=www-data` makes nginx able to
  use the socket. Because that replaces the user's own group,
  `SupplementaryGroups=osviz` keeps `/etc/osviz/clouds.yaml` and
  `/etc/osviz/opensearch.yaml` (`root:osviz`, `0640`) readable.
* **gunicorn's control socket** is `/run/osviz/gunicorn.ctl` (mode `0600`).
  Use it to see the workers or reload them:
  `sudo -u osviz /opt/osviz/venv/bin/gunicornc -s /run/osviz/gunicorn.ctl`.
* **nginx** proxies the whole site, static files included, to that socket,
  over HTTPS (port 80 only redirects and answers ACME challenges).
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
| `OSVIZ_CACHE_MINUTES`   | How long the [shared OpenStack data](#shared-openstack-data) and the usage snapshot are reused (default 15; `0` = until refreshed). `OSVIZ_USAGE_CACHE_MINUTES` is read when it is unset |
| `OSVIZ_SEARCH_CACHE_MINUTES` | How long an instance search result is kept for its CSV export (default 10; `0` = off) |
| `OSVIZ_CACHE_DIR`       | Where the shared OpenStack data, the usage snapshot, SNMP answers and instance search results live (default: systemd `CacheDirectory`, else `~/.cache/osviz`) |
| `OSVIZ_OPENSEARCH_CONFIG` | The log search tool's settings file (default `/etc/osviz/opensearch.yaml`) |
| `OSVIZ_CONFIG`          | The [settings file](#settings-file) (default `/etc/osviz/osviz.yaml`) |
| `OSVIZ_SNMP_CONFIG`     | The SNMP settings for the hypervisors' [kernel versions](#kernel-versions-over-snmp) (default `/etc/osviz/snmp.yaml`) |
| `OSVIZ_STATE_DIR`       | Where the permanent kernel version history lives (default: systemd `StateDirectory`, `/var/lib/osviz`, else `~/.local/state/osviz`) |
| `OSVIZ_DEBUG`           | `1` logs every OpenStack API request and OpenSearch query; `http` also logs headers and bodies |
| `OSVIZ_MOCK`            | `1` serves built-in demo data in every tool         |
| `OSVIZ_MOCK_DELAY`      | Seconds the demo data takes to "query OpenStack" (default 0) |

`GET /healthz` returns `{"status": "ok", "tools": [...]}` with the enabled
tools.

### Settings file

`/etc/osviz/osviz.yaml` (`OSVIZ_CONFIG`) holds settings that aren't
credentials, one section per tool; so far only the
[Provider Network Commands](#provider-network-commands) defaults
(`networks:`). It is optional: without it every tool uses its built-in
defaults. `install.sh` installs `deploy/osviz.yaml.example` the first time
(or the file given with `--settings`) as root:osviz 0640, and keeps it on
later runs. It is re-read when it changes, so edits need no restart. A
section that can't be used is reported on the tool's page, which falls back
to the built-in defaults.

### Shared OpenStack data

The big listings are fetched once and shared by every tool and every gunicorn
worker: hypervisors, host aggregates, compute services, every server in every
project, Keystone projects, flavours (with their extra specs and the projects
that may use private ones) and the Placement inventories. Each is kept in
`/var/cache/osviz` for 15 minutes (`OSVIZ_CACHE_MINUTES`). The
[Hypervisor usage](#hypervisor-usage) tool's background collection fetches all
of them, and the Aggregate Capacity, Flavours and Resource Inventory tools
(including a hypervisor's instance list) read them, so whichever tool asks
first pays for the query and the others reuse its answer. While one worker
fetches a listing, the others wait for its result instead of asking again.

These pages show how old their data is: **OpenStack data from 4 min ago ·
Refresh**. **Refresh** fetches the listings that page uses afresh, and every
other tool then sees the new copy. A failed query is not cached: the page shows
the error and the next load tries again.

The SNMP answers behind the [kernel versions](#kernel-versions-over-snmp) are
shared the same way, and the other tools (Octavia, Instance, Instance Search,
Migrations, Log search) look up what they need live.

## Octavia Visualisation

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

Each section in the panel starts with the **OpenStack CLI** commands that
print the same details, such as `openstack loadbalancer listener show <id>`,
`openstack loadbalancer member show <pool> <member>` or `openstack server
show <id>` for a member's instance. Each command, and each ID and host name in
the details (`id`, every `*_id` field, hosts and hypervisors), has a **copy**
button that works as in [Instance Search](#instance-search).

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

## Aggregate Capacity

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
  (with the disabled reason), host IP, zone, type, the
  [kernel version](#kernel-versions-over-snmp) if SNMP is configured,
  vCPU/RAM/disk usage, instance count and any other aggregates the host is
  in. Clicking a row shows the full hypervisor record, the compute service,
  CPU info, the SNMP answer and the instances on it, with the **OpenStack CLI** commands that show the same
  (`openstack hypervisor show`, `openstack compute service list --host`,
  `openstack server list --all-projects --host`). An aggregate's details start
  with `openstack aggregate show <id>`. Commands, IDs and instance UUIDs have
  **copy** buttons, as in [Instance Search](#instance-search).
* **Hypervisors in more than one aggregate** lists every host that belongs
  to several aggregates. Each aggregate name opens that aggregate at that
  hypervisor. The **N in several aggregates** button at the top jumps to it.
* **Visualise** draws every hypervisor as a dot coloured by state, inside one
  large circle per aggregate (the unassigned group is grey). The circles aren't
  labelled: the **Aggregates** legend beside the map names each one by its
  colour (eight colours, then grey), with its hypervisor count, and pointing at
  a legend entry highlights that aggregate and its hypervisors. A **dotted**
  circle is an aggregate that shares hypervisors with another.
  Hypervisors in several aggregates have a dark ring and sit where their
  aggregates' circles overlap, so shared hosts show up as overlaps. Point at a dot
  or circle for details (a circle highlights its hypervisors and legend entry); select a dot to
  open that hypervisor's row. If many aggregates all share hosts with each other,
  no set of circles can show it exactly, and some circles overlap without sharing
  a host.
* The **down** and **disabled** counts at the top are links that show only the
  hypervisors in that state (`?show=down`, `?show=disabled`): only the
  aggregates that have any, with just those hypervisors in their lists, the
  map and the several-aggregates list. **Show all hypervisors** goes back.
* Lists of more than five hypervisors get a filter box. Hosts in an
  aggregate with no hypervisor record are flagged. The URL tracks the
  selection.

The data comes from the [shared OpenStack data](#shared-openstack-data)
(aggregates, hypervisors and compute services; **Refresh** fetches them afresh).
Hypervisors are requested at microversion 2.87 or below, because Nova removed
the usage fields in 2.88.
If the cloud can't provide them, the usage bars are hidden and a notice
explains why.

`GET /aggregates/api/inventory` returns the raw data as JSON.

### Kernel versions over SNMP

With an SNMP community configured, the hypervisor table has a **Kernel**
column: the kernel release (e.g. `6.8.0-48-generic`) from each hypervisor's
`SNMPv2-MIB::sysDescr.0` (`1.3.6.1.2.1.1.1.0`), read with SNMPv2c `GET`.
Hover over it for the whole `sysDescr`. A hypervisor that doesn't answer
shows *unavailable*, with the reason in its tooltip and details. Bare metal
(Ironic) nodes are not queried. [Hypervisor usage](#hypervisor-usage) shows
the same versions (read when it collects), with a filter by version.

**Every version discovered is recorded permanently** in
`/var/lib/osviz/kernel-history.json` (systemd's `StateDirectory`; elsewhere
`OSVIZ_STATE_DIR`, else `~/.local/state/osviz`), by hypervisor name: when it
was first and last seen. When a hypervisor reports a different version, a
new entry is added, the hypervisor is marked **changed**, and its details
list the history, newest first. The file is shared by every worker and both
tools, and is never pruned; delete a hypervisor's entry by editing it (or
the whole file to start again).

The settings are in `/etc/osviz/snmp.yaml` (`OSVIZ_SNMP_CONFIG`; `root:osviz`,
`0640`, because the community is a password), re-read when the file changes.
Copy `deploy/snmp.yaml.example`, which explains each setting:

```yaml
community: "s3cret-read-only"   # the agents' read community; REPLACE_ME or none = SNMP off
port: 161
timeout: 1          # seconds per attempt
retries: 1          # resends to hosts that haven't answered
address: host_ip    # or hypervisor_hostname, service_host
cache_seconds: 600  # how long an answer is reused (failures: at most 60)
```

Every hypervisor is asked at once from one socket, so a page load waits at
most `timeout × (retries + 1)` seconds for SNMP, and answers are reused for
`cache_seconds` by every tool and gunicorn worker (in `/var/cache/osviz`). Each agent must allow the community
to read `sysDescr` (with net-snmp, `rocommunity <community> <osviz host>`), and
UDP port 161 must be open from the osviz host. Check one with:

```bash
snmpget -v2c -c '<community>' <host ip> SNMPv2-MIB::sysDescr.0
```

If no hypervisor answers, the page says so once; check the community, the
agents and the firewall.

## Flavours

Served at `/flavors/`. It shows every Nova flavour, public and private,
grouped by **type**:

* A flavour named `<type>.<size>` (exactly one dot, like `m1.large` or
  `gpu.a100`) is in its type's group.
* Any other name (`tiny`, `g1.vgpu.large`, `bm-gold`) is in a group called
  **Special cases**, always last.

Groups are sorted by type name, with numbers compared as numbers. Each
group's card shows how many flavours it has, how many instances use them,
and the range of their vCPUs, RAM and disk. It also counts the flavours that have aggregate requirements
("restricted").

**Opening a group** (click its card) widens it to the full row and lists
its flavours by size: vCPUs, then RAM, then disk. Each flavour has three
bars, **vCPUs, RAM and disk**, each relative to the group's largest, so you
can see how each size grows, for example a type whose disk stays the same
while its vCPUs and RAM grow. Disabled flavours are faded.

**Private flavours are yellow.** Their row shows which projects may use
them ("2 projects: batch, web-team"; hover for the IDs), or "no projects"
when none has been given access, so only admins can use it. A group whose
flavours are all private is yellow too, and other groups count their
private flavours. The **Instances** column counts the instances using each
flavour, in every project. The totals above the groups include instances
whose flavour has been deleted ("on unlisted flavours"). The last column
counts the hypervisors the flavour can use; ⚑ marks flavours with aggregate requirements (hover for them). The open
group is kept in the URL (`/flavors/#type-m1`), so it can be linked to.

**Choosing a flavour** opens a popup (without JavaScript, the page
`/flavors/flavor?id=<flavour id>`) with:

* the flavour's details (ID and name with copy buttons, vCPUs, RAM, disk,
  ephemeral, swap, instances, public, disabled, description) and the
  `openstack flavor show`, `openstack aggregate list --long` and `openstack
  server list --all-projects --flavor` commands
* its extra specs, with the ones checked against aggregates marked
* for a private flavour, **project access**: each project's name and ID
  (with a copy button), or how to grant access if no project has it
* the **eligible hypervisors**: name, compute host, state and status, and
  which metadata value matched each requirement, in which aggregate
* **Not eligible**: the other hypervisors (collapsed), with the
  requirement each one fails and the values its aggregates do have

Eligibility follows Nova's `AggregateInstanceExtraSpecsFilter`:

* **Which extra specs count:** keys scoped `aggregate_instance_extra_specs:`,
  and unscoped keys (no `:`). Other scopes, such as `hw:`, `resources:` and
  `trait:`, are ignored.
* **A host's metadata:** every value of each key, over all the aggregates
  the host is in. A requirement passes if any of those values matches it,
  and fails if the key is missing. So a host in no aggregate fails every
  requirement, and a flavour with no requirements can use every
  hypervisor.
* **Operators:** a requirement can start with one, as in Nova:
  * `=`: a number at least this
  * `==`, `!=`, `>=`, `<=`: numeric comparisons
  * `s==`, `s!=`, `s<`, `s<=`, `s>`, `s>=`: string comparisons
  * `<in>`: contains this text
  * `<all-in>`: contains all of these
  * `<or>`: equals one of these, e.g. `<or> a100 <or> h100`

  Without an operator, the value must be equal.

This shows what that filter allows, not where an instance will land. It
assumes the filter is enabled in the scheduler, and it doesn't consider
free capacity, availability zones, tenant isolation, Placement traits or
other filters.

The page reads flavours, aggregates, hypervisors and instances afresh each
time: four Nova calls (the instance listing is paged, so a large cloud
takes a few more), plus one per private flavour for its project access, one
Keystone call for the projects' names, and one per flavour with extra specs
on clouds older than microversion 2.61. The popups reuse that data for 5 minutes, so opening
them doesn't query Nova again. If aggregates or hypervisors can't be read,
the flavours are still shown, with eligibility "unknown"; if instances
can't be listed, their counts are "?".

Instances are counted by flavour ID or, from Nova microversion 2.47 (where
an instance records its flavour by name, not ID), by name. So instances of
a deleted flavour count towards a listed flavour with the same name.
`GET /flavors/api/inventory` returns the raw data as JSON.

## Hypervisor usage

Served at `/usage/`, with four views:

* **By aggregate**: every aggregate's hypervisor, instance and vCPU totals,
  with a page per aggregate. That page lists its hypervisors; expand one to
  see its instances (flavor, vCPUs, RAM, disk, project). The list sorts by
  name, instance count or vCPUs used. Hypervisors with more vCPUs allocated
  than their Placement limit, (physical vCPUs − reserved) ×
  `cpu_allocation_ratio`, are **shaded red**. Hypervisors in no aggregate are
  grouped as a grey **unassigned** row. With SNMP configured, each
  hypervisor's [kernel version](#kernel-versions-over-snmp) is shown under its name.
* **All hypervisors**: every hypervisor once, sortable by any column, with its
  state, the aggregates it's in, its instance count, vCPUs used (and limit)
  and, with SNMP configured, its **kernel version**. A hypervisor whose
  kernel has changed is marked **changed**, with the history of every version
  recorded and when each was first and last seen. The **Kernel** list shows
  only the hypervisors running one discovered version (or with none
  reported), and **Only empty hypervisors** those running no instances.
  **Export to CSV** downloads the hypervisors shown, with the same filters.
  Each name opens the hypervisor frame described below.
* **By flavor**: flavors grouped by type (names are `<type>.<size>`), with
  sizes in vCPU order and a page per type. Each size expands to its
  instances, with sorting on any column and a state filter. Each instance's
  **hypervisor is a link** that opens a floating frame with that
  hypervisor's details:
  * its state, aggregates, kernel (with its history if it changed), vCPUs
    against its limit, and RAM and disk allocated
  * the **OpenStack CLI** commands that show the same (`openstack hypervisor
    show`, `openstack server list --all-projects --host <host> --long`)
  * a flavour summary
  * every instance on it

  The commands and the instance and project IDs have **copy** buttons, as in
  [Instance Search](#instance-search).

  Drag the frame by its header, resize it from its corner, and close it with
  × or Esc. **Open as page ↗** shows the same details at
  `/usage/hypervisors/<name>`.
* **Not on a hypervisor**: instances with no hypervisor, e.g. never
  scheduled or shelved-offloaded, grouped by state.

Collecting the data lists every server in the cloud, which can take minutes.
It runs **in the background**, fills the [shared OpenStack data](#shared-openstack-data)
the other tools use (and reuses what they fetched), and the result is cached
for 15 minutes (`OSVIZ_CACHE_MINUTES`):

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

## Resource Inventory

Served at `/resources/`. It shows the **Placement inventory of every
hypervisor** as a grid of cells, sorted by name with numbers compared as
numbers (`compute-2` before `compute-10`). Each cell has:

* the hypervisor's name, its state and status from Nova (up or down,
  enabled or disabled, with the disabled reason), type, compute host and IP.
  The name links to the **instances on its compute host** (see below).
* a bar per **resource class** (`VCPU`, `MEMORY_MB` shown in GiB, `DISK_GB`,
  then any others such as `VGPU` or a baremetal `CUSTOM_*` class) with what
  is used against the **capacity**, (total − reserved) × allocation ratio,
  which is what Placement lets instances allocate. Bars turn amber at 85% and
  red at 95%; overcommitted resources show more than 100%.
* nested providers (vGPUs, PCI devices, bandwidth) below their hypervisor,
  each with its own bars
* **Details**: the provider UUID and compute host (with copy buttons), the
  `openstack resource provider show`, `inventory list` and `usage show`
  commands (with copy buttons; they need the `osc-placement` plugin), and
  the full inventory: total, reserved, allocation ratio, capacity, used,
  free, and min unit / max unit / step size. An open Details widens its cell
  to the full width of the grid, so the table fits without scrolling
  sideways (except on a screen too narrow for it). **Close details** at its
  end (or the Details link again) shrinks it back.

The cell's top edge is green for a hypervisor that is up and enabled, amber
when disabled, red when down, and blue for a resource provider with no Nova
hypervisor (for example a shared storage pool). A hypervisor with no resource
provider gets a cell saying so. Above the grid are the cloud's totals per
resource class.

**Filter** shows only the hypervisors whose name or compute host contains
the text, ignoring case. It filters as you type (Esc clears it) and keeps the
filter in the URL, so `/resources/?filter=gpu` can be bookmarked or shared;
without JavaScript the **Filter** button does the same.

Each page load reads Placement afresh: one call to list the providers, then
two per provider (inventories and usages), eight at a time, plus one Nova
call for the hypervisors. A provider that can't be read shows the error in
its cell, and a refused hypervisor list only loses the state badges.
`GET /resources/api/inventory` returns the raw data as JSON.

**Instances on a host** (`/resources/hosts/<host>/instances`, opened from a
hypervisor's name) lists what `openstack server list --all-projects --host
<host>` lists, with the same columns: ID (with a copy button), name, status,
networks, image and flavor, sorted by name. Each name links to the
[instance tool](#instance-network-visualisation)'s view of that instance
(when that tool is enabled). The command is shown with a copy button, and
**← All hypervisors** returns to the grid with the same filter. An image whose
name can't be read (deleted, or no Glance access) shows its ID instead.
For an Ironic node the compute host is its conductor, so the list has every
node of that conductor. `GET /resources/api/hosts/<host>/instances` returns
the raw data as JSON.

## Instance Network Visualisation

Served at `/instance/`. Enter an instance's **ID or name**. Names are matched
whole but ignoring case, in every project the credential can list (exact-case
matches are listed first). If several instances have the name, a list shows each
one's name, ID, **project name**, status, addresses, hypervisor and creation
time; choose one to see its diagram.

The diagram runs top to bottom:

* **Routers** with an interface on any of the instance's networks, with the
  external gateway, and chips for the **nodes running the router**: each L3
  agent's host with its HA state (active/standby) or DVR mode, or for OVN, the
  chassis bound to the router's gateway port.
* **Networks and subnets**: each network beside the subnets that the instance
  or a router uses (any others are listed in the network's details). Each
  subnet has chips for the **nodes running its DHCP**, from the Neutron DHCP
  ports and agents, or says DHCP is off or no agent was found (as with OVN,
  where each compute node answers DHCP itself).
* **Ports**: the instance's interfaces, with floating IPs, and a warning chip
  when port security is off.
* The **instance**, with its flavor and image.
* **Security groups**, the **hypervisor** (state, aggregates, availability
  zone) and attached **volumes** (size, type, device, boot volume).

Lines join routers to the subnets they're on, subnets to ports, ports to the
instance, and the instance to its security groups, hypervisor and volumes.
Cards show only a name and status; **click a card or chip** to open its details
in a side panel beside the diagram, such as security group rules, subnet pools
and DNS, agent heartbeats, or every field Nova or Neutron returned. Clicking
another card switches the panel to it. Close it with ×, Esc or another click on
the same card. With `OSVIZ_HORIZON_URL` set, the details link to Horizon.

The top of each panel shows the **OpenStack CLI** commands that print the
same details, such as `openstack port show <id>` for a port, or for a network
`openstack network show`, `openstack network agent list --network` and
`openstack subnet list --network`. Each command, and each ID in the details
(the instance, port, network, subnet, router, security group, volume, agent
and project IDs, and host names), has a **copy** button that puts it on the
clipboard. So do the instance ID beside its name and the IDs in the "which
instance?" list. The copy buttons work as in [Instance Search](#instance-search).
When the [Migration Status](#migration-status) tool is enabled, a
**Migration history** link beside the instance's name lists every migration
of the instance.

Parts the credential isn't allowed to read are left out, with a warning
above the diagram, rather than failing the lookup.
`GET /instance/api/lookup?q=<id or name>` returns the matches, and for a single
match the raw topology, as JSON.

## Instance Search

Served at `/address/`. Enter an **IP address or host name** to find the
instance it belongs to:

* An **IP address** is matched against the fixed IPs of Neutron ports and
  against floating IPs (through the port they're associated with). Only
  ports owned by Nova (`compute:*` or `baremetal:*`) count as instances; an
  address on a router, DHCP, load balancer or other port is reported as such.
* A **host name** is resolved through DNS and each address matched the same
  way. It is also matched against **instance names**, whole and by its first
  label (`web-01` for `web-01.example.com`), ignoring case, so instances
  whose names aren't in DNS are still found.
* **Name (regex)**, chosen in the box beside the search field: a Python
  regular expression searched for anywhere in each instance's name, ignoring
  case. `web` matches `web-01` and `old-web`; anchor it, as in `^web-\d+$`,
  to match whole names. It is checked against one listing of every
  instance's ID and name (in every project the credential can list), not
  Nova's own name filter, whose regex dialect and case handling depend on
  Nova's database. At most 100 instances are listed, by name, with a note
  when more match. An invalid expression is reported as such.
* **Include deleted**, the checkbox beside the search field, also searches
  **deleted instances**. Nova keeps a deleted instance's record (name,
  owner, project, addresses, deletion time) until an operator archives or
  purges it (`nova-manage db archive_deleted_rows` / `purge`); after that
  it can't be found here (try the [log search](#log-search)). Neutron
  removes a deleted instance's ports, so an address is matched against the
  addresses Nova recorded for it instead. Addresses are reused, so one
  address can match several deleted instances as well as a live one. Deleted
  instances are greyed out, marked **Deleted** with the time they were
  deleted, listed after a live instance of the same name, newest first,
  and not linked to the instance tool or console. It needs the `admin` role
  and makes more Nova calls, so it is off by default.

Each match is listed with its **instance ID** (a link to the
[instance tool](#instance-network-visualisation) when that is enabled), **name**,
**owner** (the user who created it), **project**, status, addresses and what
it matched by. When the address or name isn't unique, every matching
instance is listed. `GET /address/api/lookup?q=<address or name>` returns
the same as JSON (404 when nothing matched); add `&mode=regex` for a name
regex and `&deleted=1` to include deleted instances (each row then has
`deleted` and `deleted_at`).

Each instance ID has a **copy** button (a clipboard icon) that puts the ID on
the clipboard (it needs JavaScript, and the clipboard works best over HTTPS).
The button of the ID you copied last stays highlighted in green, so you can
see which one is on the clipboard (until you copy something else); it flashes
red if copying failed.
**Export to CSV**, below the results, downloads them (`/address/export.csv`, same `q`, `mode` and `deleted`)
with the columns `instance_id`, `instance_name`, `owner`, `owner_id`,
`project`, `project_id`, `status`, `deleted_at` (empty for a live instance),
`addresses` (space-separated) and `matched_by`. Values starting with `=`, `+`, `-` or `@` get a leading `'` so
spreadsheets don't treat them as formulas.

The export uses the result the page has just shown, so it downloads at once
instead of querying OpenStack again. Each search's result is kept for 10
minutes (`OSVIZ_SEARCH_CACHE_MINUTES`; `0` turns this off) in
`instance-search/` under the cache directory, which all gunicorn workers
share. After that, or for a search the page hasn't run, the export searches
afresh. The page itself always searches afresh.

## Bare Metal

Served at `/baremetal/`. It lists every **Ironic node** (name and UUID,
provision and power state, maintenance, the instance on it, the BMC with a
link to its web interface, resource class, vendor, conductor and driver),
with totals by provision state. The search box finds a node by its **name
or UUID**, the **UUID of the instance** on it, a **MAC address** of one of
its ports (any common spelling) or its **BMC address**; one match opens its
card at once.

Each node has a **card** (`/baremetal/node/<UUID or name>`):

* **Hardware**: what the machine really is: manufacturer and model, serial
  number (with a copy button), SKU, firmware (BIOS) version, CPU model and
  count, memory, disks, NICs, boot mode and PXE interface. It comes from
  the hardware **inventory** collected when the node was inspected:
  Ironic's own store (Ironic 2023.1 or later, `openstack baremetal node
  inventory save`), else ironic-inspector's data. A node that was never
  inspected only has its scheduling properties (CPUs, memory, root disk,
  vendor), and a note says so.
* **Management controller (BMC)**, derived from the node's `driver_info`:
  the first of `ipmi_address`, `redfish_address`, `drac_address`,
  `ilo_address`, `irmc_address`, `xclarity_address`, `ibmc_address` and
  `snmp_address` that is set gives the protocol and address, with its port
  and username. **Open the BMC web interface** links to `https://<address>/`
  (a Redfish address keeps its own scheme and port). Beside it are
  `ipmitool` commands (power status, `fru print`, `mc info`, `lan print`,
  the event log and Serial-over-LAN) or Redfish `curl` commands, with
  copy buttons and `<password>` in place of the password, which Ironic
  never reveals. The BMC address and MAC the inspection reported are shown
  too, with a warning when they differ from what Ironic manages. When
  `driver_info` has no address, the inspected one is used.
* **Instance**: the instance deployed on the node (linked to the
  [instance tool](#instance-network-visualisation), with its console icon),
  project, flavor and addresses, and what Ironic deployed (`instance_info`).
* **State**, **identity and scheduling** (resource class, traits, owner and
  lessee, conductor group, chassis), **conductor** (alive or not) and the
  **driver** with every hardware interface.
* **Network ports and cabling**: each Ironic port's MAC, PXE, physical
  network, the **switch and switch port** it is cabled to
  (`local_link_connection`), its port group (bond) and the Neutron port
  bound to it with network and IPs. The inspected NICs show their speed,
  hardware and the switch ports LLDP reported.
* Disks (model, size, SSD or HDD, serial, WWN), firmware components and
  BIOS settings, when Ironic has them.
* The `openstack baremetal ...` commands that show the same, and every raw
  field (node, `driver_info`, `driver_internal_info`, `instance_info`,
  properties, `extra`, the inventory and each port).

Passwords, keys, tokens, SNMP communities and the instance's config drive
(its user data) are never shown: Ironic masks its own password fields as
`******`, and the tool hides any other field that looks like a secret.

**Links from the other tools.** Nova's Ironic driver names each node's
hypervisor after the node's UUID, so wherever a tool shows an instance that
runs on bare metal, a **bare metal icon** (a server chassis) beside its ID
opens the node's card: Instance Search (deleted instances too: the node
they ran on), the instance tool (its header and list, and its hypervisor
card, which becomes a **Bare metal node** card with the machine's model,
serial number and BMC), Octavia members, and the instances of Ironic
hypervisors in Aggregate Capacity, Hypervisor usage and Resource Inventory.
`/baremetal/instance/<instance UUID>` redirects to the card of the node
running that instance. The icons appear only when this tool is enabled.

`GET /baremetal/api/nodes` (add `?q=` to search) and
`GET /baremetal/api/node/<UUID or name>` return the same as JSON, the node
with the derived `bmc`.

In demo mode, `bm-node-01` runs the instance `bm-db-01`
(http://127.0.0.1:5000/instance/?q=bm-db-01), `bm-node-02` is managed over
Redfish, and `bm-node-03` is in maintenance after a failed clean and was
never inspected.

## Log search

Served at `/logs/`. It searches the logs your cloud ships to OpenSearch (by
default Kolla's fluentd indices, `flog-*`), using the
[`opensearch-py`](https://pypi.org/project/opensearch-py/) client:

* **Host**: optional. Limits the search to one hypervisor or control node.
  As you type, it suggests the hosts OpenStack knows, labelled `hypervisor`
  (running `nova-compute`) or `control`, with the services each runs. Use
  the arrow keys and Enter, or click, to pick one. The suggestions come from
  Nova compute services, Neutron agents and Cinder services and are cached
  for 10 minutes. Any host name can be typed. It is matched as a phrase
  against the host field (`Hostname`); an FQDN also matches its short name.
* **Program**: chosen from a list of OpenStack services (the `programname`
  field), or **All programs**. Entries ending in `*`, like `nova*`, match
  every program starting with that name (`nova-api`, `nova-compute`, …).
  The list can be changed in the [settings](#settings).
* **Search text**: optional, matched against the message field (`Payload`)
  in one of two ways:
  * **Regex** (the default): a regular expression, matched anywhere in a
    word (see the syntax below).
  * **Text**: the words you type, in that order, ignoring case and the
    punctuation between them. Use it for anything a regex can't find in an
    analysed field: an instance or request UUID, an IP address, a path such
    as `servers/detail`, or a phrase such as `No valid host`.
* **Time range**: the last 24 hours unless you choose another: the last 15
  minutes to 30 days, or **Custom range…** with a start and an optional end
  (in UTC; no end means now).

Choose whether to ignore case and search. Every box is optional; with none
filled in you get the newest lines in the time range. The newest matches
are listed (200 by default): the time (UTC, `YYYY-MM-DD HH:MM:SS`), host,
program and the `Payload` text, with the matching text highlighted. The host
and program link to the same search on that host or program only.
`GET /logs/api/search?host=…&program=…&q=…&mode=regex&range=24h&ci=1` (or
`range=custom&from=2026-10-27T09:00&to=…`) returns the result as JSON, and
`GET /logs/api/hosts?q=…` returns the suggestions.

The expression uses OpenSearch's Lucene regular expression syntax, not
Python's or PCRE:

* `.` `*` `+` `?` `|` `( )` `[ ]` `{ }` and `\` work as usual. `"` is
  special, so escape it as `\"`.
* There are no anchors: `^` and `$` aren't supported. The tool wraps the
  expression in `.*( ).*`, so it matches anywhere.
* The optional Lucene operators are off, so `@ & ~ < > #` are plain
  characters.
* If the message field is **analysed text** (like Kolla's `Payload`), the
  expression is matched against **single words** after analysis. `timed out`
  then matches nothing, but `time[sd]` does. To match across whole lines,
  set the message field to a keyword sub-field in the settings, if your
  mapping has one. Lines longer than that field's `ignore_above` (often 256)
  aren't indexed there and won't be found.

Regular expressions starting with `.*` can't use the index, so a search reads
every term in the time range. Narrow the range or pick a host or program if
a search is slow.

### OpenSearch credentials

If OpenSearch accepts anonymous searches, the tool needs no credentials:
leave them out of the settings. Otherwise it reads OpenSearch with its own
credentials, not the OpenStack ones: a **username and password** (HTTP basic
auth), which works on any OpenSearch version, or on OpenSearch 3.7 and later
an [API key](#an-api-key-opensearch-37). Give it a dedicated user that can
only read the log indices.

#### A read-only user

With the Security plugin's internal user database (on by default), a
security administrator creates a role, a user and the mapping between them
with the REST API:

```bash
OS=https://opensearch.example.com:9200
PW=$(openssl rand -base64 24)    # the new user's password; keep it for opensearch.yaml

curl -u admin -X PUT "$OS/_plugins/_security/api/roles/osviz_logs_read" \
  -H 'Content-Type: application/json' -d '{
    "cluster_permissions": ["cluster_composite_ops_ro"],
    "index_permissions": [{"index_patterns": ["flog-*"], "allowed_actions": ["read"]}]
  }'
curl -u admin -X PUT "$OS/_plugins/_security/api/internalusers/osviz" \
  -H 'Content-Type: application/json' \
  -d "{\"password\": \"$PW\", \"description\": \"osviz log search (read-only)\"}"
curl -u admin -X PUT "$OS/_plugins/_security/api/rolesmapping/osviz_logs_read" \
  -H 'Content-Type: application/json' -d '{"users": ["osviz"]}'

curl -u "osviz:$PW" "$OS/flog-*/_search?size=0"   # check: the user can search
```

List every index pattern the tool searches in `index_patterns`. If the
cluster enforces a password policy that the generated password fails, add a
symbol to it. If your internal users are managed in `internal_users.yml`
and `roles.yml` with `securityadmin.sh`, add the same entries there instead.
Any account the cluster's authentication backends accept over basic auth
also works, e.g. an LDAP or Active Directory service account mapped to a
read-only role.

Put the user in the settings file:

```yaml
username: osviz
password: "…"        # quote it if it contains : # ' " or starts with a symbol
```

To **change the password**, run the `internalusers` `PUT` again with a new
one, then update `opensearch.yaml`. The file is re-read when it changes, so
no restart is needed.

#### An API key (OpenSearch 3.7+)

Instead of a user, the tool can authenticate with an **API key**, sent as
`Authorization: ApiKey <key>`. API keys need **OpenSearch 3.7 or later**, with the feature enabled in the Security
plugin's `config.yml`:

```yaml
config:
  dynamic:
    api_tokens:
      enabled: true
```

Apply it with `securityadmin.sh`. Only a **security administrator** (a user
with `cluster:admin/plugins/security/api_token`) can create keys.
`deploy/opensearch-token.py` creates one. It needs only Python 3, so run it
from a checkout on any machine that can reach OpenSearch. Give it the
OpenSearch API URL; it prompts for the username and password:

```bash
deploy/opensearch-token.py https://opensearch.example.com:9200 --index 'flog-*' --output opensearch.yaml
# OpenSearch username: admin
# Password for admin:
# Checked: the key can search flog-* (10000+ documents)
# Wrote opensearch.yaml. Install it with:
#   sudo deploy/install.sh --opensearch-config opensearch.yaml
```

The key is **read-only**: `read` on the given index patterns (`--index` can
be repeated) and `cluster_composite_ops_ro`. The script tests it with a
search. Without `--output`, it prints only the key. Other options:

| Option | Purpose |
|---|---|
| `--index PATTERN` | index pattern the key may read (repeatable; default `logs-*`) |
| `--days N` | how long the key is valid (default 90, OpenSearch's usual maximum) |
| `--name NAME` | key name (default `osviz-<host>-<date>`); names can't be reused |
| `--cacert FILE` / `--insecure` | verify OpenSearch's certificate with FILE, or not at all |
| `--username USER` | don't prompt for the username |
| `--output FILE` / `--force` | write a complete `opensearch.yaml` (mode 0600) / overwrite it |

With `--output`, the file has `api_key:` instead of `username:` and
`password:`; set one or the other, not both. **Keys expire.** Before then,
create a new one and install it. The file is
re-read when it changes, so no restart is needed. Revoke the old key with
`DELETE /_plugins/_security/api/apitokens/<id>` (the id is in the file's
comments) or in OpenSearch Dashboards.

### Settings

`/etc/osviz/opensearch.yaml` (`root:osviz`, `0640`, or
`OSVIZ_OPENSEARCH_CONFIG`). The full example is in
`deploy/opensearch.yaml.example`:

```yaml
url: http://opensearch.example.com:9200   # the REST API (usually port 9200), not Dashboards
#username: osviz            # only if OpenSearch needs credentials
#password: "…"              # or, instead of both: api_key: "os_…" (OpenSearch 3.7+)
index: "flog-*"             # comma-separated patterns
verify: true                # for https: true, false, or a CA bundle path
timeout: 30                 # seconds
max_results: 200
fields:
  timestamp: "@timestamp"
  host: Hostname
  program: programname
  message: Payload
#programs: ["nova*", nova-api, nova-compute]   # the program list (default: OpenStack's services)
```

The defaults suit Kolla's fluentd logs. Set `fields` to your log documents'
field names if they differ, and `programs` to replace the program list. The
page shows the URL, the index, the user (or `anonymous`) and the fields in
use, never the password or key.

## Migration Status

Served at `/migrations/`. It lists every Nova migration updated in the
**last 24 hours**: live migrations, cold migrations, resizes and
evacuations. For each one it shows the instance (linked to the
[instance tool](#instance-network-visualisation) when that is enabled), the type, the
**source and destination hypervisor** and the status:

* **Running** (green): `pre-migrating`, `preparing`, `migrating`, `running`,
  `post-migrating`, `confirming`, `reverting`, `cancelling`. The last column
  shows **how long it has been running**, counting up every second.
* **Queued** (yellow): `queued`, `accepted`, with how long it has waited. An
  evacuation or live migration whose destination the scheduler hasn't
  chosen yet shows "not chosen yet".
* **Failed** (red): `error`, `failed`.
* **Awaiting confirmation** (blue): `finished`, a cold migration or resize
  that waits for the resize to be confirmed or reverted.
* **Completed** (grey): `completed`, `confirmed`, `reverted`, `done`,
  `cancelled`, with how long it took.

Running migrations are listed first, longest-running at the top, then queued,
failed and the rest, newest first. The counts at the top show how many there
are of each. The table **refreshes every 30 seconds** without reloading the
page, or on **Refresh now**. Refreshing pauses while the browser tab is hidden
and catches up when you return. Without JavaScript, the whole page reloads
every 30 seconds instead. Times are UTC and come from Nova's `created_at`.

When the [log search](#log-search) tool is enabled, each migration's source
hypervisor has a **Logs for this instance** link. It searches that host's
logs for the instance UUID (as Text), from 15 minutes before the migration
started to 15 minutes after it last changed, or until now while it is still
running or queued.

Each instance UUID has a **copy** button, as in [Instance Search](#instance-search);
the highlight of the one you copied survives the refreshes.
An instance deleted since its migration shows "not found (deleted?)".
Instance names are cached for an hour, so each refresh makes one Nova call,
plus one per instance it hasn't seen before. `GET /migrations/api/migrations`
returns the migrations as JSON.

### One instance's migration history

`/migrations/instance/<instance id>` lists **every migration Nova has on
record** for one instance, newest first, whatever its state, in the same
table (refreshing the same way). The [instance view](#instance-network-visualisation)
links to it as **Migration history**. Nova keeps migration records for as
long as the instance exists, unless its database has been purged. `GET
/migrations/api/instance/<instance id>` returns them as JSON.

## Provider Network Commands

Served at `/networks/`. It writes the `openstack` CLI commands that create a
**VLAN provider network**, for an administrator to paste into a shell with
**admin credentials**. **It creates nothing itself.** The VLAN **must already
exist on the physical network**: created on the switches and trunked to every
hypervisor (and network node, for DHCP) on the physical network. Neutron only
tags the traffic; it doesn't configure the switches.

The form asks for:

* **VLAN tag** (1-4094) and **IP prefix** (IPv4 `/29` or larger, or IPv6), both required;
* **Physical network**, the Neutron physical network (bridge mapping) the
  VLAN is trunked on;
* **Network name** and **Subnet name**, by default `vlan<tag>` and
  `<network>-subnet`;
* **Gateway**, by default the prefix's first address, or `none`;
* **Allocation range**, the start and end of the addresses Neutron hands to
  ports (`--allocation-pool`). Either end left empty comes from the prefix:
  its usable addresses less the gateway (the larger side when the gateway is
  in the middle). The gateway must be outside it;
* **DHCP**: whether Neutron runs a DHCP server on the network;
* **Disable port security**: adds `--disable-port-security` to `network create`,
  so new ports get no security groups or anti-spoofing checks (e.g. for
  routers, firewalls or VRRP appliances on the VLAN);
* **DNS servers**, which start as the defaults from the
  [settings file](#settings-file). Only those of the subnet's IP version are
  used;
* **Shared with projects**: a filterable list of Keystone projects. Each one
  gets an `access_as_shared` RBAC policy (rather than `--share`, which would
  give the network to every project).

As soon as the required fields are filled, the commands appear below the
form, updating as you type: `network create` (`--provider-network-type vlan
--provider-physical-network <physnet> --provider-segment <tag>`), `subnet
create` (always with `--allocation-pool`; IPv6 adds `--ip-version 6` and `--ipv6-address-mode slaac` without
DHCP or `dhcpv6-stateful` with it), and one `network rbac create` per project.
Each has a copy button, and **Copy all** copies them as one block with the
projects named in comments. The page warns when the name is taken or the
prefix overlaps an existing subnet (networks, subnets and RBAC policies are
re-read at most once a minute).

**When a network already uses the VLAN** on that physical network, the page
says so and writes the commands that **modify it** to match the form
instead, by ID and only for what differs, each with a note of the change
(from → to):

* `network set`: `--name` (only when a name is typed), and
  `--enable-port-security`/`--disable-port-security`;
* `subnet set` on its subnet with the same prefix: `--name` (only when typed),
  `--gateway`, `--no-allocation-pool --allocation-pool` (only when a range is
  typed), `--dhcp`/`--no-dhcp` and `--no-dns-nameservers --dns-nameserver …`.
  Empty gateway and range fields keep the subnet's own. Without a subnet for
  the prefix, `subnet create` adds one; its other subnets are left alone;
* `network rbac create` for each chosen project not yet sharing it, and
  `network rbac delete` (marked in red) for each `access_as_shared` policy of
  a project not chosen. Neutron refuses that while the project still has ports
  on the network.

When nothing differs it says so. A network shared with every project
(`--share`) gets a warning with the `network set --no-share` command, and an
IPv6 subnet's address mode can't be changed (a warning says it would have to
be recreated). The form
is kept in the URL, so a link reproduces it. `GET /networks/api/commands`
takes the same parameters and returns the commands as JSON (400 until they
are complete and valid).

The defaults, in `/etc/osviz/osviz.yaml`:

```yaml
networks:
  physical_network: physnet1          # the Physical network field's default
  physical_networks: [physnet1]       # suggested in that field
  dns_servers: [10.0.0.53, 10.0.1.53] # the DNS servers field's default
  dhcp: true                          # whether the DHCP box starts ticked
  disable_port_security: false        # whether "Disable port security" starts ticked
  network_name: "vlan{vlan}"          # {vlan}, {prefix} (e.g. 192.0.2.0-24)
  subnet_name: "{network}-subnet"     # also {network}
```

## Instance console

Wherever a tool shows an instance ID, there is a **console icon** (a
terminal window) beside it:

* Instance Search results
* the instance tool's header, its list of instances sharing a name, and
  its instance panel
* member instances in the Octavia tool
* the instances of each hypervisor in Aggregate Capacity, Hypervisor usage
  and Resource Inventory
* Migration Status and an instance's migration history

The icon opens `/console/<instance id>` in a popup window. One window is
reused for every instance, and without JavaScript it opens in a new tab.
The popup shows:

* the instance's name, status and ID (with a copy button)
* its **console log**, what `openstack console log show <id>` prints:
  the last 500 lines by default. **Last** chooses 100, 500 or 2000 lines,
  or the whole log, and **Refresh** reads it again. The log scrolls to its
  end, where the latest output is.
* the `openstack console log show` and `openstack console url show`
  commands, with copy buttons
* **Open VNC console**, which asks Nova for a new noVNC console URL (what
  `openstack console url show <id>` prints) and opens it in a new tab. The
  URL carries a short-lived token, so it is only made when you click the
  link. If the cloud has no noVNC proxy, or the instance has no VNC
  console (an Ironic node, for example), the tab shows Nova's error.

**The VNC console is interactive.** Anyone who can reach the site can type
into any instance's console the suite's credential can open, which with
an `admin` credential is every instance. So
[restrict who can reach the site](#with-deployinstallsh) (for example with
an [Okta sign-in](OKTA.md)). An empty log usually means the image doesn't
write to a serial console (`console=ttyS0`), or the instance hasn't booted.

In demo mode every instance has the same demo boot log, and the VNC link
shows a page explaining that there is no real console.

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

### OpenSearch requests

`OSVIZ_DEBUG` also logs every request the log search tool sends to
OpenSearch (logger `osviz.opensearch`) as a `curl` command with the exact
query, so you can replay it or paste the body into Dashboards' Dev Tools:

```
INFO osviz.opensearch: OpenSearch request as anonymous: curl -sS -X POST -H 'Content-Type: application/json' 'http://opensearch.example.com:9200/flog-*/_search' -d '{"size": 200, ... "query": {"bool": {"filter": [...], "must": [{"regexp": {"Payload": {"value": ".*(No valid host).*", ...}}}]}}, ...}'
INFO logs_viz.backend: OpenSearch flog-* host='compute-01' program='nova*' pattern='No valid host' now-24h..now -> 200 in 412 ms
```

The password or API key is never logged: the command has `<password>` or
`<api_key>` in its place, so fill it in before running it. The second line
is logged for every search, with or without `OSVIZ_DEBUG`. With
`OSVIZ_DEBUG=http`, each response body is logged as well (the first 20,000
characters), and those contain log lines from your cloud.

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

**Log search: `… opensearch.yaml does not exist` or `… is not readable`**:
install the settings with `--opensearch-config FILE`, as `root:osviz`
`0640`. **`OpenSearch refused the credentials for user … (401)`**: the
username or password is wrong (or, for an API key, it has expired or been
revoked). Test with `curl -u osviz "$OS/flog-*/_search?size=0"`. **`OpenSearch
search failed (404) … rather than OpenSearch Dashboards?`**: `url:` points at
Dashboards (or a proxy), not the REST API; use the address and port (usually
9200) that answers `curl "$OS/_cluster/health"`. **`No index matches …
(404)`**: no index fits `index:`; list them with `curl "$OS/_cat/indices"`.
**No matches, with a warning that no index matches or a field doesn't
exist**: the settings file names an index or fields the logs don't have,
often a file kept from an older example (`index: logs-*`, `host: host.name`,
`message: message`). Remove `index:` and `fields:` to use Kolla's defaults,
or correct them. **`OpenSearch didn't answer within … s`**: the search was
too slow; narrow it as the message says. **`Couldn't reach OpenSearch`**: check `url:`, the port and any firewall
between the osviz host and OpenSearch. **`User …
may not search … (403)`**: the user's role doesn't cover every pattern in
`index:`; add them to the role's `index_patterns`, or for an API key create
one with the right `--index`. **`OpenSearch rejected the search`**: usually an invalid
regular expression (see the syntax above). **No host suggestions**: the
OpenStack credential can't list compute services or agents; the warning
appears in `/logs/api/hosts`, and typed host names still work.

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
instance_viz/               instance tool: backend, viewmodel (cards, details, edges), mock, templates, static
migration_viz/              migrations tool: backend (os-migrations, cached instance names), viewmodel (states, durations), mock, templates, static
logs_viz/                   log search tool: config (opensearch.yaml), backend (OpenSearch query, host list), viewmodel, mock, templates, static
deploy/                     install.sh, systemd units, nginx site (and Okta snippets), clouds/opensearch/snmp/okta.yaml examples, okta_config.py, opensearch-token.py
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
* The Octavia, aggregates and instance tools query the APIs live, with no
  caching. A large load balancer makes one Neutron query per member, and one
  Nova query per distinct instance.
* The instance tool shows routers attached to the instance's networks by an
  interface, not routers whose gateway is on them, which on a provider
  network could be hundreds.
* The migrations tool only shows migrations updated in the last 24 hours, so
  one stuck in `running` with no update for longer doesn't appear.
* The log search tool shows at most `max_results` lines (the newest), with
  no paging, and the time window is relative to now.
* The aggregates page renders every hypervisor, with its instance list, in
  one response, so it gets large on clouds with thousands of hypervisors.

## Licence

OpenStack Visualiser is free software, licensed under the
[GNU General Public License, version 3 or later](LICENSE)
(`GPL-3.0-or-later`). Each source file starts with the licence notice and an
`SPDX-License-Identifier: GPL-3.0-or-later` line. The two icons in
`osviz/templates/osviz/_copy_icon.html` and `_console_icon.html` are drawn from
other sources (named in those files) and aren't covered by that notice.
