# Deploying the browser app

The iPhone web app, guests and the Cast to Couchloom Shortcut all need one HTTPS address that
phones trust. The receiver cannot make such an address itself, so the owner runs a reverse proxy
that has the certificate and forwards to the receiver. The proxy runs in one of two places:

```
A. on the TV box:        iPhone ──HTTPS──> proxy on the TV ──HTTP──> 127.0.0.1:8772 (receiver)
B. on another computer:  iPhone ──HTTPS──> proxy ──HTTPS, over your LAN──> TV:8773 (receiver)
```

Do you already run Caddy, nginx, Nginx Proxy Manager, Traefik or the Home Assistant add-on
somewhere at home? Then B is the least work.

## The short version

1. Pick a name in a domain you own, such as `cast.example.net` ([step 1](#1-pick-an-owner-hostname)).
2. Point it at the computer the proxy runs on ([step 2](#2-local-dns-point-the-name-at-the-proxy)).
3. On the TV, open Couchloom Cast › **Settings › Browser access**. Enter the **Address**
   (`https://cast.example.net`). If the proxy is on another computer, choose
   **Reverse proxy runs on › Another computer** and enter that computer's address.
4. Open **Proxy configuration** there and scan the code: it is the whole text for Caddy or nginx,
   ready to paste. Give the proxy a certificate for the name
   ([step 3](#3-certificate-dns-01-from-a-public-ca)) and reload it.
5. Choose **Test**. Every step says what works, or what to change.
6. Choose **Set up an iPhone** and scan the codes with the phone.

The same settings can be printed on the TV box: `couchloom-cast-doctor --proxy-config caddy`
(or `nginx`), and `couchloom-cast-doctor` runs the same test.

There is no shortcut around the certificate. Safari will not run the app, keep its sign-in
cookie or install it to the Home Screen on a certificate warning. Nothing in Couchloom Cast
turns verification off. Do not use a self-signed certificate or a CA of your own. Every iPhone would
have to install a profile and then turn on full trust for it in **Settings › General › About ›
Certificate Trust Settings**. Safari and the Home Screen app would work after that, but the phone
would trust that CA for every site, guests would have to do the same, and **Test** on the TV reports
such a certificate as not trusted.

## 1. Pick an owner hostname

Use a name in a domain you own, for example `cast.example.net`. It never has to be reachable
from the internet, but it must be in a real public domain, because public CAs issue
certificates only for those names.

- Good: `cast.example.net`, `tv.home.example.org` (a subdomain of a domain you control).
- Not possible: `.local`, `.lan`, `.home.arpa`, a bare IP address, or a name you do not own.
  No public CA will issue for them.

## 2. Local DNS: point the name at the proxy

Phones on your Wi-Fi must resolve the name to the LAN address of the computer the proxy runs on
(the TV box in A, the other computer in B), for example `192.168.1.40`. Give that computer a
fixed address (a DHCP reservation in the router) first. In B, give the TV box one too: the proxy
connects to it by address.

Choose one:
- **Router or local DNS** (recommended). Add a host override: `cast.example.net → 192.168.1.40`.
  This works in most routers (DNS host override), Pi-hole (Local DNS records), AdGuard Home
  (DNS rewrites), dnsmasq (`address=/cast.example.net/192.168.1.40`) or Unbound
  (`local-data: "cast.example.net. A 192.168.1.40"`).
- **Public DNS with a private address**. Create an `A` record `cast.example.net → 192.168.1.40`
  at your DNS host. It reveals nothing useful, but some routers block private answers
  (DNS-rebind protection). If yours does, allow the name, or use the router override instead.

Check it from a phone on the Wi-Fi. Open `https://cast.example.net` after step 4. Before
that, run `dig +short cast.example.net` on a computer on the same network.

iCloud Private Relay and "Limit IP Address Tracking" do not affect names that resolve to
private addresses. If a phone uses a VPN or custom DNS profile, it must also use the local
resolver for this name.

## 3. Certificate: DNS-01 from a public CA

The proxy is not reachable from the internet, so use the **DNS-01** challenge. The ACME client
proves you control the domain by creating a TXT record through your DNS provider's API. No port
is opened to the internet.

- Use an API token limited to that one zone, with DNS edit permission only. Store it in a
  root-only file or a systemd credential. Never put it in this repository, Home Assistant or
  logs.
- **Caddy**: build it with the DNS plugin for your provider (`xcaddy build --with
  github.com/caddy-dns/<provider>`). Caddy then issues and renews certificates by itself.
- **nginx**: use an ACME client with DNS-01, such as certbot with a
  `certbot-dns-<provider>` plugin, or lego or acme.sh. Example:

  ```sh
  certbot certonly --dns-<provider> --dns-<provider>-credentials /etc/letsencrypt/<provider>.ini \
    -d cast.example.net --deploy-hook "systemctl reload nginx"
  ```

## 4. Reverse proxy

The proxy must do all of the following:
- Forward everything (`/`, `/api/…`, `/downloads/…`) to the address **Proxy configuration** shows:
  `http://127.0.0.1:8772` in A, `https://<TV address>:8773` in B (more on B [below](#a-proxy-on-another-computer)).
- **Keep the browser's `Host`**, or send it as `X-Forwarded-Host`. The receiver refuses any
  host that is not exactly the one in `browser.origin`.
- **Pass `Origin` through unchanged.** It is required for every state change and for the
  events socket.
- Add `X-Forwarded-For` and `X-Forwarded-Proto: https`.
- Upgrade **WebSockets** on `/api/v1/events`.
- Allow **long requests**: pairing waits up to a few minutes, and the events socket stays open.
- Allow **file chunks**: uploads are sent in chunks of a few MiB, so set a body limit of at
  least 16 MiB and turn off request buffering.
- Do not cache anything.
- Leave the headers the receiver sends untouched (CSP, Referrer-Policy and so on).

The **Address** on the TV (setting `browser.origin`, reported as `browser_origin`) must be exactly
what phones open, for example `https://cast.example.net`. With no address set, the browser listener
serves only a page that explains this step.

The files below are complete examples for a proxy on the TV box (A), with extras such as HSTS. The
text on the TV is the smallest one that works, already filled in.

### Caddy

```caddyfile
cast.example.net {
	tls {
		dns <provider> {env.DNS_API_TOKEN}
	}
	encode zstd gzip
	header Strict-Transport-Security "max-age=31536000"

	reverse_proxy 127.0.0.1:8772 {
		# Caddy keeps Host and Origin, adds X-Forwarded-For/-Proto/-Host and upgrades WebSockets.
		# Caddy has no proxy read timeout by default, so long polls and the events socket stay open.
		flush_interval -1
	}
	request_body {
		max_size 16MB
	}
}
```

### nginx

```nginx
map $http_upgrade $connection_upgrade { default upgrade; '' close; }

server {
    listen 443 ssl;
    http2 on;
    server_name cast.example.net;

    ssl_certificate     /etc/letsencrypt/live/cast.example.net/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/cast.example.net/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000" always;

    client_max_body_size 16m;
    proxy_request_buffering off;
    proxy_buffering off;

    location / {
        proxy_pass http://127.0.0.1:8772;
        proxy_http_version 1.1;
        proxy_set_header Host              $http_host;
        proxy_set_header X-Forwarded-Host  $http_host;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Origin            $http_origin;
        proxy_set_header Upgrade           $http_upgrade;
        proxy_set_header Connection        $connection_upgrade;
        proxy_read_timeout 1h;
        proxy_send_timeout 1h;
    }
}

server {
    listen 80;
    server_name cast.example.net;
    return 301 https://$host$request_uri;
}
```

If the proxy uses a non-standard port (for example `:8443`), the origin includes it
(`https://cast.example.net:8443`). The receiver's origin must then match it, and the
Shortcut's address must include it too.

### A proxy on another computer

`127.0.0.1:8772` cannot be reached from another computer, and it stays that way. When you enter the
proxy's address on the TV, the receiver opens a second port for it, **8773**, with these rules:

- **Encrypted.** It speaks TLS with the TV's own certificate, so sign-in cookies never cross your
  network in the clear. The proxy must check that certificate; the generated text includes it.
- **One address.** Only the address you entered may connect. Everybody else is refused.
- **A shared secret.** Every request must carry the `X-Couchloom-Proxy` header with the secret from
  the generated text. Keep that text private, like a password.
- It is closed again when you choose **This TV** or **Turn off**. Turning off also throws the secret
  away, so copy the configuration again after turning browser access back on.
- Renewing the TV's certificate, or a new address for the TV, needs a new copy too. **Test** then
  says the proxy cannot reach the TV.

If the TV box has a firewall, allow port 8773 from the proxy's address only.

For **Caddy** and **nginx**, use the generated text. The certificate block at the end of the nginx
text goes into its own file, as the comment there says. In others, set the same things by hand:

| Proxy | What to set |
|---|---|
| Nginx Proxy Manager, Home Assistant's Nginx Proxy Manager add-on | Proxy host: scheme `https`, forward to the TV's address, port `8773`, **Websockets Support** on. In **Advanced**, paste the `proxy_set_header X-Couchloom-Proxy`, `proxy_set_header Host`, `proxy_ssl_…` and `client_max_body_size` lines of the nginx text, with the certificate file in a folder the add-on can read. |
| Traefik | A router for the name, and a service with `https://<TV address>:8773`. A `serversTransport` with `serverName: couchloom-cast.local` and the certificate in `rootCAs`; a `headers` middleware with `customRequestHeaders: X-Couchloom-Proxy`. Traefik passes the host and WebSockets by itself. |

Only the generated Caddy and nginx texts have been tried against the receiver. For the others, trust
**Test**: it checks everything a phone needs.

If the proxy runs in a container, the address the TV sees is usually that of its host. When it is
another one, **Test** says which address connected.

### Tailscale instead of a proxy

If the TV box and the iPhone are in the same tailnet with HTTPS certificates on, Tailscale can
be the proxy (A), without a domain or DNS of your own. On the TV box:

```sh
tailscale serve --bg 8772
```

Set the address it prints (`https://<tv>.<tailnet>.ts.net`) on the TV, with the proxy on **This TV**,
and run **Test**. Guests are not in your tailnet, so guest access does not work this way. Do not
use Funnel: it puts the TV on the internet. This path is not tested by the project.

## 5. Check it

On the TV: **Settings › Browser access › Test**. The TV opens its own address the way a phone does and
sends a one-time code that only this receiver can answer. In order:

| Step | What it checks |
|---|---|
| Name | The name resolves on the TV's network, to an address phones can use |
| Connection | Something answers there |
| Certificate | It is trusted, for this name and not expired; a warning when its renewal is overdue |
| Reaches this TV | This receiver answers, not another site or another TV |
| Headers | `Host` and `Origin` arrive as the browser sent them; a warning without `X-Forwarded-For` |
| Sign-in cookie | A cookie comes back `Secure`, `HttpOnly`, `SameSite=Strict`, and is sent on |
| Live updates | The WebSocket upgrade works |
| Web app | The page opens, with its security headers |

`couchloom-cast-doctor` runs the same test. The TV trusts the same public authorities as phones do,
but it is not a phone: it cannot see that a phone uses another DNS server.

From a computer on the same Wi-Fi, for a second opinion:

```sh
node web/tools/check-deploy.mjs https://cast.example.net
```

| Check | Fails when |
|---|---|
| TLS certificate trusted | Self-signed or private CA, wrong name, expired, or less than 20 days left |
| Receiver reachable | The proxy points somewhere else, or the receiver is down |
| Browser origin | `browser_origin` is unset or differs in scheme, host or port |
| App page, deep links, service worker | The receiver does not serve `web/src/`, or there is no SPA fallback |
| CSP, nosniff, referrer policy | The proxy strips or overrides the receiver's headers |
| Cookies | A cookie is seen without Secure, HttpOnly, SameSite=Strict or Path=/, or has a Domain |
| WebSocket upgrade | The proxy drops `Upgrade`/`Connection`, or times out |
| Mixed content | The page or its scripts reference `http://` or `ws://` |

The session cookie (`__Host-couchloom`) appears only after pairing, so the tool reports it as
not observable. On a paired iPhone, you can confirm it in Safari's Web Inspector from a Mac
(see DEVICE-CHECKS.md).

Then choose **Set up an iPhone** in **Settings › Browser access**, scan the first code with the
iPhone, pair, and send a link from the Shortcut.

## Renewal

- Certificates from public ACME CAs are short-lived (90 days or less), so renewal must be
  automatic.
- **Caddy** renews about 30 days before expiry and reloads without a restart. Keep the DNS
  token valid. Caddy logs renewal failures.
- **certbot** installs a timer (`systemctl list-timers | grep certbot`). Test it with
  `certbot renew --dry-run`. The `--deploy-hook` reloads nginx after each renewal.
- **Monitor**: `check-deploy.mjs` fails when fewer than 20 days remain. Run it weekly, for
  example from a systemd timer or Home Assistant's command-line sensor, and alert on a non-zero
  exit.
- If the DNS token is rotated or revoked, renewals fail silently until the certificate
  expires. Update the token in the ACME client the same day.
- An expired certificate stops the web app and the Shortcut on every phone. The Android app
  and the TV are not affected: they use the receiver's own pinned TLS.

## What not to do

- Do not expose port 8772 on the LAN or the internet, and do not bind it to `0.0.0.0`: it is plain
  HTTP. For a proxy on another computer, use the setting on the TV, which opens 8773 with TLS.
- Do not turn off the check of the TV's certificate in the proxy (`tls_insecure_skip_verify`,
  `proxy_ssl_verify off`).
- Do not port-forward 443 from the internet. Guests use the TV's guest QR while on your Wi-Fi.
- Do not add a certificate-warning bypass, a self-signed CA profile, or
  `NODE_TLS_REJECT_UNAUTHORIZED=0` anywhere.
- Do not change the `Origin` header, and do not set `Access-Control-Allow-Origin` in the
  proxy.
