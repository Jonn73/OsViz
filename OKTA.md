# Signing in with Okta

These instructions put the OpenStack Visualiser behind an Okta sign-in.
Only people your Okta organisation lets in can reach it. The suite shows
internal addresses and topology and holds an OpenStack credential that may
be an admin one, so restrict access whatever method you use.

Open-source nginx has no OAuth2/OpenID Connect client of its own (only the
commercial NGINX Plus does). The standard setup is **oauth2-proxy**
alongside nginx:

```
browser ──► nginx :443 ──auth_request──► oauth2-proxy 127.0.0.1:4180 ◄──► Okta
                 │                         (sign-in, session cookie)
                 └──────── proxy_pass ───► gunicorn (osviz) unix socket
```

1. For every request, nginx makes a subrequest to oauth2-proxy
   (`auth_request`). The answer is 202 if the browser has a valid session
   cookie, 401 if not.
2. On a 401, nginx sends the browser to oauth2-proxy's sign-in, which
   redirects to Okta. After the Okta login, Okta returns to
   `/oauth2/callback`. oauth2-proxy checks the tokens, sets its session
   cookie and sends the browser back to the page it first asked for.
3. Signed-in requests go to the app as before.

The app itself needs no change and doesn't use the identity. nginx passes
the user name and email to it in headers, and they appear in nginx's and
oauth2-proxy's logs.

**The installer can do this for you.** Steps 3 to 5 below (oauth2-proxy's
configuration, its systemd service and the nginx changes) are what
`deploy/install.sh --okta-config okta.yaml` sets up. You still create the Okta app
(step 1) and install the oauth2-proxy binary (step 2). Fill in a copy of
`deploy/okta.yaml.example` with the app's values; see "Okta sign-in" in the
README. The rest of this guide explains the setup, and is the manual way, for
example for a site you manage yourself. Don't use both: when switching to the
installer, remove the manual `oauth2-proxy.service` (`sudo systemctl disable --now
oauth2-proxy`), whose own settings would otherwise keep answering on
`127.0.0.1:4180`.

Throughout, replace:

| Placeholder           | With                                                         |
|-----------------------|--------------------------------------------------------------|
| `osviz.example.com`   | the site's host name (the nginx `server_name`)               |
| `example.okta.com`    | your Okta domain (or custom Okta domain)                     |
| `<client id>`, `<client secret>` | the values from the Okta app (step 1)             |

## Contents

1. [Create the Okta app](#1-create-the-okta-app)
2. [Install oauth2-proxy](#2-install-oauth2-proxy)
3. [Configure oauth2-proxy](#3-configure-oauth2-proxy)
4. [Run it under systemd](#4-run-it-under-systemd)
5. [Change the nginx site](#5-change-the-nginx-site)
6. [Test it](#6-test-it)
7. [Signing out](#7-signing-out)
8. [Limiting access to an Okta group](#8-limiting-access-to-an-okta-group)
9. [Serving under a sub-path](#9-serving-under-a-sub-path)
10. [Things to know](#10-things-to-know)
11. [Troubleshooting](#11-troubleshooting)

## 1. Create the Okta app

You need an Okta administrator account that can create app integrations.

1. In the Okta Admin Console, open **Applications → Applications → Create
   App Integration**.
2. Choose **OIDC - OpenID Connect** as the sign-in method and **Web
   Application** as the application type, then **Next**.
3. Fill in:
   * **App integration name**: `OpenStack Visualiser`
   * **Grant type**: **Authorization Code** (the default). Also tick
     **Refresh Token** if you want sessions kept alive without sending
     users back to Okta (see `cookie_refresh` in step 3).
   * **Sign-in redirect URIs**: `https://osviz.example.com/oauth2/callback`
   * **Sign-out redirect URIs**: `https://osviz.example.com/`
   * To start the sign-in from the Okta dashboard's app tile: **Login
     initiated by**: **Either Okta or App**, and **Initiate login URI**:
     `https://osviz.example.com/oauth2/start`. Not the callback: a
     dashboard sign-in arrives there with only `?iss=`, and oauth2-proxy has
     no sign-in of its own to finish, so it answers 500. (The
     `/oauth2/callback` location in step 5 redirects that case to
     `/oauth2/start` too.)
   * **Assignments**: **Limit access to selected groups**, and pick the
     groups whose members may use the visualiser (operators or cloud
     admins, for example). Okta refuses to sign in anyone else, so this
     is the simplest access control.
4. **Save**. On the app's **General** tab, note the **Client ID** and the
   **Client secret**. Keep the secret out of version control and tickets.
5. Work out the **issuer URL**:
   * If your organisation has API Access Management (most do, and every
     developer organisation does), use the default custom authorisation
     server: `https://example.okta.com/oauth2/default`. To check, open
     **Security → API → Authorization Servers** and look for `default`.
   * Otherwise use the org authorisation server: `https://example.okta.com`.

   The issuer must match exactly, with no trailing slash. Check it with:

   ```bash
   curl -s https://example.okta.com/oauth2/default/.well-known/openid-configuration | python3 -m json.tool | grep '"issuer"'
   ```

## 2. Install oauth2-proxy

oauth2-proxy is a single static binary. Get the latest release's
`linux-amd64` archive from
<https://github.com/oauth2-proxy/oauth2-proxy/releases> (or `linux-arm64`
on ARM servers), and check it against the release's `sha256sum.txt`:

```bash
VERSION=v7.x.y        # the latest release on the page above
ARCH=linux-amd64
cd /tmp
curl -LO https://github.com/oauth2-proxy/oauth2-proxy/releases/download/$VERSION/oauth2-proxy-$VERSION.$ARCH.tar.gz
curl -LO https://github.com/oauth2-proxy/oauth2-proxy/releases/download/$VERSION/oauth2-proxy-$VERSION.$ARCH-sha256sum.txt
sha256sum -c oauth2-proxy-$VERSION.$ARCH-sha256sum.txt
tar xzf oauth2-proxy-$VERSION.$ARCH.tar.gz
sudo install -m 0755 oauth2-proxy-$VERSION.$ARCH/oauth2-proxy /usr/local/bin/oauth2-proxy
oauth2-proxy --version
```

The checksum file's name has varied between releases; use the one listed
on the release page. To update later, repeat with the new version and
`sudo systemctl restart oauth2-proxy`.

Create a system user for it:

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin oauth2-proxy
```

## 3. Configure oauth2-proxy

Generate a cookie secret (32 random bytes, URL-safe base64):

```bash
openssl rand -base64 32 | tr -- '+/' '-_'
```

Write `/etc/oauth2-proxy/osviz.cfg`:

```toml
## Okta (OpenID Connect)
provider              = "oidc"
provider_display_name = "Okta"
oidc_issuer_url       = "https://example.okta.com/oauth2/default"
client_id             = "<client id>"
client_secret         = "<client secret>"
redirect_url          = "https://osviz.example.com/oauth2/callback"
code_challenge_method = "S256"
scope                 = "openid email profile"

## Who may sign in. Okta's app assignments already limit this; "*" accepts
## any email address Okta vouches for. Use your domain(s) to be stricter.
email_domains = ["*"]
# allowed_groups = ["osviz-users"]   # see "Limiting access to an Okta group"

## Only answer nginx's auth subrequests: nginx proxies to the app itself.
http_address     = "127.0.0.1:4180"
reverse_proxy    = true
upstreams        = ["static://202"]
set_xauthrequest = true              # X-Auth-Request-User / -Email for nginx
skip_provider_button = true          # go straight to Okta, no "Sign in with" page

## Session cookie
cookie_name     = "_osviz_auth"
cookie_secret   = "<the generated secret>"
cookie_secure   = true
cookie_httponly = true
cookie_samesite = "lax"
cookie_expire   = "12h"              # how long a sign-in lasts
# cookie_refresh = "1h"              # needs the Refresh Token grant and "offline_access" in scope

## Logging (to the journal)
request_logging = false              # nginx already logs every request
auth_logging    = true               # sign-ins and refusals, with the email
```

Protect it, since it holds the client and cookie secrets:

```bash
sudo chown root:oauth2-proxy /etc/oauth2-proxy/osviz.cfg
sudo chmod 0640 /etc/oauth2-proxy/osviz.cfg
```

Notes on the settings:

* `cookie_expire` sets how long a sign-in lasts, whatever the length of
  Okta's own session. When it runs out, the next page load goes back
  through Okta. If the user still has an Okta session, they come straight
  back without typing anything.
* `cookie_refresh` renews the session in the background with a refresh
  token, so the session lasts until Okta revokes it rather than for a fixed
  time. To use it:
  1. Tick **Refresh Token** on the Okta app.
  2. Add `offline_access` to `scope`.
  3. Set `cookie_refresh` shorter than `cookie_expire`.
* With the org authorisation server (`oidc_issuer_url =
  "https://example.okta.com"`), everything else stays the same.

## 4. Run it under systemd

Write `/etc/systemd/system/oauth2-proxy.service`:

```ini
[Unit]
Description=oauth2-proxy (Okta sign-in for the OpenStack Visualiser)
After=network-online.target
Wants=network-online.target

[Service]
User=oauth2-proxy
Group=oauth2-proxy
ExecStart=/usr/local/bin/oauth2-proxy --config=/etc/oauth2-proxy/osviz.cfg
Restart=on-failure
RestartSec=5

NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=

[Install]
WantedBy=multi-user.target
```

Start it, and check it answers:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now oauth2-proxy
systemctl status oauth2-proxy
curl -s http://127.0.0.1:4180/ping          # OK
curl -si http://127.0.0.1:4180/oauth2/auth | head -1   # HTTP/1.1 401 Unauthorized (no cookie yet)
```

If it doesn't start, `journalctl -u oauth2-proxy -n 50` shows why. Common
reasons are an unreachable issuer URL or a cookie secret of the wrong
length.

## 5. Change the nginx site

Edit the deployed site, `/etc/nginx/sites-available/osviz` (or
`/etc/nginx/conf.d/osviz.conf` on distributions without `sites-available`).
`deploy/install.sh` keeps a site file that you have edited, unless you pass
`--force-nginx`, so the changes survive re-deploys. If you do force it, the
previous file is kept as a backup; copy these changes back from it.

First check that nginx has the `auth_request` module. Ubuntu, Debian and
nginx.org packages do:

```bash
nginx -V 2>&1 | grep -o http_auth_request_module
```

Change only the HTTPS (`listen 443`) server block. The port-80 block still
answers ACME challenges and redirects everything else to HTTPS. Add the
three oauth2 locations and `/healthz`, and add the `auth_request` lines to
the existing `location /`:

```nginx
server {
    listen 443 ssl;
    server_name osviz.example.com;

    # ... ssl_* lines unchanged ...

    # oauth2-proxy's own pages: /oauth2/sign_in, /oauth2/start,
    # /oauth2/callback (Okta returns here), /oauth2/sign_out.
    location /oauth2/ {
        proxy_pass http://127.0.0.1:4180;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # Where to return after signing in: the page first asked for. An
        # error_page redirect keeps the original $request_uri, query included.
        proxy_set_header X-Auth-Request-Redirect $request_uri;
        # Okta's tokens make large cookies; the callback's headers need room.
        proxy_buffer_size 16k;
        proxy_buffers 8 16k;
    }

    # The subrequest auth_request makes for every other request:
    # 2xx = signed in, 401 = not.
    # Okta returns here with ?code=...&state=... (or ?error=...&state=...).
    # A sign-in started from the Okta dashboard tile arrives with only ?iss=
    # if the app's Initiate login URI is the callback: oauth2-proxy would
    # answer 500, so start a sign-in instead.
    location = /oauth2/callback {
        if ($arg_state = "") {
            return 302 /oauth2/start?rd=%2F;
        }
        proxy_pass http://127.0.0.1:4180;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffer_size 16k;
        proxy_buffers 8 16k;
    }

    location = /oauth2/auth {
        internal;
        proxy_pass http://127.0.0.1:4180;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Uri $request_uri;
        proxy_set_header Content-Length "";
        proxy_pass_request_body off;
        proxy_buffer_size 16k;
        proxy_buffers 8 16k;
    }

    # Health checks (monitoring, load balancers) don't sign in.
    location = /healthz {
        proxy_pass http://osviz;
        proxy_set_header Host $host;
    }

    location / {
        auth_request /oauth2/auth;
        # Not signed in: oauth2-proxy's sign-in, which (skip_provider_button)
        # redirects to Okta. "=" with no code passes on its 302.
        error_page 401 = /oauth2/sign_in;

        # Who signed in, for the app (unused today) and the access log.
        auth_request_set $osviz_user  $upstream_http_x_auth_request_user;
        auth_request_set $osviz_email $upstream_http_x_auth_request_email;
        proxy_set_header X-Forwarded-User  $osviz_user;
        proxy_set_header X-Forwarded-Email $osviz_email;

        # oauth2-proxy may refresh the session cookie during the check.
        auth_request_set $auth_cookie $upstream_http_set_cookie;
        add_header Set-Cookie $auth_cookie;

        # Unchanged from the shipped site:
        proxy_pass http://osviz;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_read_timeout 300s;
    }
}
```

If you enabled the `Strict-Transport-Security` header at server level,
repeat it inside `location /`. An `add_header` in a location replaces every
`add_header` inherited from the server block.

Large Okta cookies can also exceed nginx's default request header size.
oauth2-proxy splits cookies over 4 KB into `_osviz_auth_0`, `_osviz_auth_1`
and so on, but the browser sends them all back. If you see `400 Request
Header Or Cookie Too Large`, add this to the server block:

```nginx
    large_client_header_buffers 4 32k;
```

**Optional: the user in nginx's access log.** Put a log format in the
`http` context, for example in `/etc/nginx/conf.d/osviz-log.conf`:

```nginx
log_format osviz_user '$remote_addr - $osviz_email [$time_local] "$request" '
                      '$status $body_bytes_sent "$http_referer" "$http_user_agent"';
```

Then use it in the HTTPS server block:

```nginx
    access_log /var/log/nginx/access.log osviz_user;
```

Check and apply:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

## 6. Test it

From any machine:

```bash
curl -sI https://osviz.example.com/ | grep -iE '^(HTTP|location)'
# HTTP/2 302
# location: https://example.okta.com/oauth2/default/v1/authorize?...redirect_uri=https%3A%2F%2Fosviz.example.com%2Foauth2%2Fcallback...

curl -s https://osviz.example.com/healthz
# {"status": "ok", ...}
```

Then, in a private browser window:

1. Open `https://osviz.example.com/migrations/`. You should land on the
   Okta login page.
2. Sign in as someone assigned to the app. You should come back to
   `/migrations/`, not the portal.
3. Sign in as someone **not** assigned. Okta should refuse with "User is
   not assigned to the client application".
4. Check `journalctl -u oauth2-proxy` for the sign-in line with the email
   address.

## 7. Signing out

`https://osviz.example.com/oauth2/sign_out` clears oauth2-proxy's cookie.
The visualiser has no sign-out link of its own; bookmark this one. With
only that, the user is still signed in to Okta, so the next visit signs
them straight back in.

To end the Okta session too, so the next visit asks for the password
again:

1. Add this to `osviz.cfg`:

   ```toml
   backend_logout_url = "https://example.okta.com/oauth2/default/v1/logout?id_token_hint={id_token}&post_logout_redirect_uri=https%3A%2F%2Fosviz.example.com%2F"
   ```

   For the org authorisation server, the path is `/oauth2/v1/logout`.
2. Make sure `https://osviz.example.com/` is in the Okta app's
   **Sign-out redirect URIs**.
3. Restart oauth2-proxy.

## 8. Limiting access to an Okta group

The Okta app's assignments (step 1) are usually enough. You may want
oauth2-proxy to check a group as well: for example, the app is assigned
widely for other reasons, or you want the group in the logs. In that case,
Okta has to send a `groups` claim.

**Default custom authorisation server** (`.../oauth2/default`):

1. Open **Security → API → Authorization Servers → default → Claims →
   Add Claim**.
2. Set:
   * **Name**: `groups`
   * **Include in token type**: **ID Token**, **Always**
   * **Value type**: **Groups**
   * **Filter**: *Starts with* `osviz` (or *Matches regex* `.*` for all
     groups). Keep the filter narrow, because every group goes into the
     cookie.
   * **Include in**: **Any scope**
3. Leave `scope` in `osviz.cfg` as it is.

**Org authorisation server** (`https://example.okta.com`):

1. Open the app's **Sign On** tab → **OpenID Connect ID Token → Edit**.
2. Set **Groups claim type** to **Filter**, the name to `groups`, and the
   filter to *Starts with* `osviz`.
3. Add `groups` to `scope` in `osviz.cfg`:
   `scope = "openid email profile groups"`.

Then set in `osviz.cfg`, and restart oauth2-proxy:

```toml
oidc_groups_claim = "groups"
allowed_groups    = ["osviz-users"]
```

To pass the groups to the app as well, add this to nginx's `location /`:

```nginx
        auth_request_set $osviz_groups $upstream_http_x_auth_request_groups;
        proxy_set_header X-Forwarded-Groups $osviz_groups;
```

Someone signed in to Okta but outside the group gets oauth2-proxy's
"403 Forbidden" page, and a refusal line appears in its log.

## 9. Serving under a sub-path

If the suite is served under a sub-path of another site (the commented
`location /osviz/` block at the end of `deploy/nginx-osviz.conf`), move
oauth2-proxy under it too:

* In `osviz.cfg`, set:

  ```toml
  proxy_prefix = "/osviz/oauth2"
  redirect_url = "https://ops.example.com/osviz/oauth2/callback"
  ```

  Then use `cookie_path = "/osviz"` if the cookie should only go to the
  visualiser.
* In Okta, set the sign-in redirect URI to
  `https://ops.example.com/osviz/oauth2/callback`.
* In nginx, rename the locations to `/osviz/oauth2/` and
  `= /osviz/oauth2/auth`. Point `auth_request` at `/osviz/oauth2/auth` and
  `error_page 401` at `/osviz/oauth2/sign_in`, and add both lines to the
  `location /osviz/` block.

## 10. Things to know

* **Background requests when the session expires.** Some pages fetch
  updates without a page load:
  * the migrations table (every 30 seconds)
  * the usage tool's collection status and hypervisor panel
  * the log search host autocomplete

  Once the cookie has expired, those requests get a redirect to Okta, which
  the browser won't follow for a background request. The page stops
  updating (the migrations page keeps its last table) until it is
  reloaded, and the reload goes through Okta. A longer `cookie_expire`, or
  `cookie_refresh`, makes this rare.
* **The CSV export and the JSON APIs** (`/address/export.csv`,
  `/*/api/...`) are behind the sign-in too. Scripts that used them without
  a browser need the session cookie, or a separate nginx `location` that
  allows them by IP address, for example:

  ```nginx
  location /migrations/api/ { allow 10.0.0.5; deny all; proxy_pass http://osviz; ... }
  ```
* **`/healthz` stays open** for monitoring. It only reports which tools are
  enabled.
* **Okta outages** stop new sign-ins. Existing sessions keep working until
  their cookie expires, because oauth2-proxy checks the cookie locally.
* **Clocks.** Token validation is time-sensitive. Keep the server's clock
  synchronised (`timedatectl` should show "System clock synchronized: yes").
* **Restart order** doesn't matter. If oauth2-proxy is down, nginx answers
  every request except `/healthz` with a 500 error.
* **The OpenStack credential is unchanged.** Every signed-in user still
  acts with the suite's single OpenStack credential. Okta decides who can
  open the site, not what they can see in it.

## 11. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Okta: "The 'redirect_uri' parameter must be a Login redirect URI in the client app settings" | `redirect_url` in `osviz.cfg` and the app's **Sign-in redirect URIs** differ. They must match exactly: scheme, host, path, and no trailing slash. |
| Okta: "User is not assigned to the client application" | Working as intended for unassigned users. Otherwise assign the user or their group on the app's **Assignments** tab. |
| Okta: `invalid_scope` | A scope in `scope` doesn't exist on that authorisation server. On the default custom server, `groups` isn't a scope (use the claim from step 8 instead). Using `offline_access` needs the **Refresh Token** grant ticked. |
| oauth2-proxy won't start: "cookie_secret must be 16, 24, or 32 bytes" | Generate it again with the `openssl` command in step 3, and don't add quotes or newlines inside the value. |
| oauth2-proxy log: "failed to discover OIDC configuration: unexpected status "401"" with `E0000015` ("You do not have permission to access the feature you are requesting") | The organisation has no API Access Management, so the custom authorisation server (`/oauth2/default`) isn't available. Use the org authorisation server: `oidc_issuer_url` (`issuer_url` in `okta.yaml`) = `https://example.okta.com`, with no path. For groups, see step 8's org server instructions. |
| oauth2-proxy log: "failed to discover OIDC configuration" / "issuer did not match" | `oidc_issuer_url` is wrong: no trailing slash, and `/oauth2/default` only for the custom server. Also check the server can reach Okta (proxy, firewall). |
| `500` at `/oauth2/callback?iss=...` when opening the app from the Okta dashboard | The app's **Initiate login URI** is the callback. Set it to `https://osviz.example.com/oauth2/start` (step 1); the `/oauth2/callback` location in step 5 also redirects such requests there. |
| Sign-in loops back to Okta again and again | The cookie isn't being kept. Use `https://` (`cookie_secure = true` drops it on plain HTTP), make sure `add_header Set-Cookie $auth_cookie;` is in `location /`, and that the browser isn't blocking cookies for the site. |
| `500 Internal Server Error` on every page, and nginx's error log says "auth request unexpected status: 502" | oauth2-proxy isn't running or isn't on `127.0.0.1:4180`. Check `systemctl status oauth2-proxy`. |
| `502 Bad Gateway` at `/oauth2/callback`, and nginx's error log says "upstream sent too big header" | Raise `proxy_buffer_size`/`proxy_buffers` in the `/oauth2/` location (step 5). |
| `400 Request Header Or Cookie Too Large` | Add `large_client_header_buffers 4 32k;` (step 5), and narrow the Okta groups filter so fewer groups go into the cookie. |
| "403 Forbidden" page from oauth2-proxy after a successful Okta login | `email_domains` or `allowed_groups` refused the user. The oauth2-proxy log names the reason. For groups, check the ID token carries a `groups` claim (step 8). |
| After signing in, you land on `/` instead of the page you asked for | The `/oauth2/` location is missing `proxy_set_header X-Auth-Request-Redirect $request_uri;`, or `error_page` points somewhere other than `/oauth2/sign_in`. |
| The migrations page stops refreshing after some hours | The session expired (see "Background requests" above). Reload the page. |

oauth2-proxy logs to the journal (`journalctl -u oauth2-proxy -f`). Each
sign-in and refusal is logged with the email address and the reason.
nginx's `error.log` shows failed auth subrequests.
