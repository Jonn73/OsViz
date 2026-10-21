# Octavia LB Visualiser

A small Flask web application, served by gunicorn behind nginx, that uses the
OpenStack SDK to look up an Octavia load balancer by IP address or DNS name and
draw its topology:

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
| Member         | Details, Instance, Instance details, Port, plus a Horizon link if configured |

Lines show the relationships. Solid lines go to default pools and members,
dashed blue lines are L7 `REDIRECT_TO_POOL` policies, and dotted lines go to
health monitors and to pools that no listener uses. Hovering over a card
highlights its connections, and lines to unhealthy members are coloured. Each
section can be linked to directly, e.g. `/?q=203.0.113.25#pool-<id>--details`.

## How the lookup works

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

`GET /api/lookup?q=<ip-or-name>` returns the same data as JSON.
`GET /healthz` is a liveness check.

## Layout

```
wsgi.py                     gunicorn entry point (with ProxyFix for nginx)
octavia_viz/__init__.py     Flask app, routes, configuration
octavia_viz/resolve.py      input validation and DNS resolution
octavia_viz/backend.py      OpenStack SDK queries → plain dicts
octavia_viz/apilog.py       debug logging of OpenStack API requests
octavia_viz/viewmodel.py    topology → diagram cards, tiers and edges
octavia_viz/mock.py         demo data (OCTAVIA_VIZ_MOCK=1)
octavia_viz/templates/      Jinja templates
octavia_viz/static/         CSS and the JS that draws connector lines
deploy/                     nginx site, systemd unit, clouds.yaml example
tests/                      pytest suite (runs against the demo data)
```

## Running locally

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt

# Demo data, no cloud needed:
OCTAVIA_VIZ_MOCK=1 flask --app wsgi run

# A real cloud (any openstacksdk configuration works):
export OS_CLOUD=mycloud          # entry from clouds.yaml
flask --app wsgi run
```

Open http://127.0.0.1:5000/?q=203.0.113.25.

Run the tests with `pip install pytest && pytest`.

## Configuration

| Variable                | Purpose                                             |
|-------------------------|-----------------------------------------------------|
| `OS_CLOUD`, `OS_*`      | Standard openstacksdk settings                      |
| `OS_CLIENT_CONFIG_FILE` | Path to `clouds.yaml`                               |
| `OCTAVIA_VIZ_CLOUD`     | Cloud name. Overrides `OS_CLOUD`                    |
| `OCTAVIA_VIZ_REGION`    | Region name                                         |
| `OCTAVIA_VIZ_MOCK`      | `1` to serve the built-in demo data                 |
| `OCTAVIA_VIZ_HORIZON_URL` | Horizon base URL, e.g. `https://horizon.example.com/dashboard`; adds a link from each member to its instance |
| `OCTAVIA_VIZ_DEBUG`     | `1` logs every OpenStack API request; `http` also logs headers and bodies (see below) |

**Permissions:** the app only reads. A project-scoped `reader` sees only that
project's load balancers and floating IPs. To look up any load balancer in the
cloud, use a credential with Octavia's global/admin reader role
(`load-balancer_global_observer` or `admin`). Amphora details always require
admin. Without them, those sections show a notice. Member instances
need Neutron port and Nova server read access in the members' project. For
members in other projects, that means a cloud-wide reader or admin.

## Deploying with nginx

```bash
sudo useradd --system --home /opt/octavia-viz octavia-viz
sudo mkdir -p /opt/octavia-viz /etc/octavia-viz
sudo cp -r wsgi.py octavia_viz requirements.txt /opt/octavia-viz/
sudo python3 -m venv /opt/octavia-viz/venv
sudo /opt/octavia-viz/venv/bin/pip install -r /opt/octavia-viz/requirements.txt

sudo cp deploy/clouds.yaml.example /etc/octavia-viz/clouds.yaml   # then edit
sudo chown root:octavia-viz /etc/octavia-viz/clouds.yaml && sudo chmod 640 /etc/octavia-viz/clouds.yaml

sudo cp deploy/octavia-viz.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now octavia-viz

sudo cp deploy/nginx-octavia-viz.conf /etc/nginx/sites-available/octavia-viz
sudo ln -s /etc/nginx/sites-available/octavia-viz /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

gunicorn listens on `/run/octavia-viz/gunicorn.sock`. The socket is
group-owned by `www-data` so nginx can reach it; change `Group=` on
distributions where nginx runs as `nginx`. nginx serves `/static/` directly.
The nginx config also shows how to host the app under a sub-path using
`X-Forwarded-Prefix`.

This page shows internal addresses and topology, so use the `allow`/`deny`
or `auth_basic` lines in the nginx config, or put the app behind your SSO
proxy.

## Debugging OpenStack API calls

Set `OCTAVIA_VIZ_DEBUG=1` to log every HTTP request the app makes to
OpenStack. That includes Keystone authentication, version discovery, Octavia
and Neutron calls, and connections that fail. You get one line per request,
which cloud it connected to, and a summary after each lookup:

```
INFO octavia_viz.api: Connecting to cloud 'octavia-viz' (region RegionOne, auth v3applicationcredential via https://keystone.example.com:5000/v3)
INFO octavia_viz.api: POST https://keystone.example.com:5000/v3/auth/tokens -> 201 in 84 ms [req-9f1c…] (keystone.example.com:5000)
INFO octavia_viz.api: GET https://octavia.example.com:9876/v2.0/lbaas/loadbalancers?vip_address=203.0.113.9 -> 200 in 31 ms [req-41ab…] (octavia.example.com:9876)
INFO octavia_viz.api: GET https://neutron.example.com:9696/v2.0/floatingips?floating_ip_address=203.0.113.9 -> 200 in 22 ms [req-0c77…] (neutron.example.com:9696)
INFO octavia_viz.api: GET https://octavia.example.com:9876/v2.0/octavia/amphorae?loadbalancer_id=… -> 403 in 12 ms [req-5d02…] (octavia.example.com:9876)
WARNING octavia_viz.api: GET https://octavia.example.com:9876/v2.0/lbaas/listeners/… FAILED after 30004 ms: ConnectFailure: …
INFO octavia_viz.api: Lookup 203.0.113.9: 1 load balancer(s), 10 API request(s), 412 ms in API, 655 ms total
```

The value in brackets is the OpenStack request ID. Search for it in the
Octavia, Neutron or Keystone service logs to find the server side of a call.
5xx responses and failed connections are logged at `WARNING`.

`OCTAVIA_VIZ_DEBUG=http` also turns on keystoneauth's wire logging, which
records every request as a `curl` command plus the full response headers and
bodies. Tokens appear only as SHA256 hashes and authentication requests are
never logged, but response bodies (load balancer details, IPs and so on) are.
Use this mode only while troubleshooting.

Under systemd:

```bash
sudo systemctl edit octavia-viz        # add: [Service]  Environment=OCTAVIA_VIZ_DEBUG=1
sudo systemctl restart octavia-viz
journalctl -u octavia-viz -f
```

## Troubleshooting

**`Auth plugin requires parameters which were not given: auth_url`**: this
comes from openstacksdk when it can't find a cloud configuration and falls
back to `OS_*` environment variables. The app checks for this at startup and
on each lookup. It logs `OpenStack configuration problem: …` with the exact
cause, and the page shows the same message. Usual causes:

* gunicorn was started without `OS_CLOUD`. For example, it was run by hand,
  or started by a unit that has no `Environment=` lines. Start it through
  `systemctl`, or export both variables before running gunicorn:
  `OS_CLOUD=octavia-viz OS_CLIENT_CONFIG_FILE=/etc/octavia-viz/clouds.yaml gunicorn …`
* `clouds.yaml` isn't readable by the service user. openstacksdk skips
  unreadable files without saying so. The error message lists the groups
  the process actually has. The unit runs with `Group=www-data` (for the
  socket), which replaces the user's own `octavia-viz` group, so it needs
  `SupplementaryGroups=octavia-viz` to read a `root:octavia-viz` 0640 file.
  `sudo -u octavia-viz cat …` keeps the user's normal group and can succeed
  when the service fails. Test the way the service runs instead:
  `sudo -u octavia-viz -g www-data cat /etc/octavia-viz/clouds.yaml`.
* `clouds.yaml` is in a home directory (`~/.config/openstack/`). The unit sets
  `ProtectHome=true`, which hides `/home` and `/root`, so use
  `/etc/octavia-viz/clouds.yaml`.
* `OS_CLOUD` doesn't match the entry name under `clouds:`.

## Limitations

* Matches are on the primary VIP and floating IPs. Octavia's
  `additional_vips` can't be used as a list filter, so they aren't matched.
* Every lookup queries the APIs live, with no caching. A load balancer with
  many pools makes one members call per pool. Each member adds a Neutron
  port query and, for each distinct instance, a Nova server fetch, so pools
  with hundreds of members take noticeably longer.
