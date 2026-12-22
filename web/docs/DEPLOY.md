# Deploying the browser app

The iPhone web app, guests and the Cast to Couchloom Shortcut all need one HTTPS address that
phones trust. The receiver does not serve HTTPS to browsers itself. It listens on
**`127.0.0.1:8772` (plain HTTP, loopback only)**. The owner runs a reverse proxy on the TV box
that ends TLS and forwards to it.

```
iPhone Safari ──HTTPS──> cast.example.net:443 (Caddy or nginx on the TV box) ──HTTP──> 127.0.0.1:8772 (receiver)
```

This page covers four steps: choose a name, point it at the TV, get a trusted certificate, and
configure the proxy. At the end, check the result with `web/tools/check-deploy.mjs`.

There is no shortcut around the certificate. Safari will not run the app, keep its sign-in
cookie or install it to the Home Screen on a certificate warning. Nothing in Couchloom Cast
turns verification off. Do not use a self-signed certificate. Phones would have to install and
fully trust a profile, which is a bigger risk than the problem it solves.

## 1. Pick an owner hostname

Use a name in a domain you own, for example `cast.example.net`. It never has to be reachable
from the internet, but it must be in a real public domain, because public CAs issue
certificates only for those names.

- Good: `cast.example.net`, `tv.home.example.org` (a subdomain of a domain you control).
- Not possible: `.local`, `.lan`, `.home.arpa`, a bare IP address, or a name you do not own.
  No public CA will issue for them.

## 2. Local DNS: point the name at the TV box

Phones on your Wi-Fi must resolve the name to the TV box's LAN address, for example
`192.168.1.40`. Give the TV box a fixed address (a DHCP reservation in the router) first.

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

The box is not reachable from the internet, so use the **DNS-01** challenge. The ACME client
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
- Forward everything (`/`, `/api/…`, `/downloads/…`) to `http://127.0.0.1:8772`.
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

Then set the receiver's browser origin to exactly that address, for example
`https://cast.example.net` (setting `browser.origin`, reported as `browser_origin`). With no
origin set, the browser listener serves only a page that explains this step.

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
        proxy_set_header Host              $host;
        proxy_set_header X-Forwarded-Host  $host;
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

If the TV box uses a non-standard port (for example `:8443`), the origin includes it
(`https://cast.example.net:8443`). The receiver's origin must then match it, and the
Shortcut's address must include it too.

## 5. Check it

From a computer on the same Wi-Fi:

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

Then, on an iPhone, open the address, pair from **Settings › Connections › Browser access** on
the TV, and send a link from the Shortcut.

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

- Do not expose `127.0.0.1:8772` on the LAN or the internet, and do not bind it to `0.0.0.0`.
  Only the proxy should reach it.
- Do not port-forward 443 from the internet. Guests use the TV's guest QR while on your Wi-Fi.
- Do not add a certificate-warning bypass, a self-signed CA profile, or
  `NODE_TLS_REJECT_UNAUTHORIZED=0` anywhere.
- Do not change the `Origin` header, and do not set `Access-Control-Allow-Origin` in the
  proxy.
