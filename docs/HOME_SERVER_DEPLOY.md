# Home Server Deployment Guide

This is the simplest safe-ish way to let other people reach OmniCore: Connect from the internet:

```text
friends -> https://chat.yourdomain.com -> router ports 80/443 -> Caddy -> OmniCore: Connect on 127.0.0.1:8000 -> SQLite data/
```

Do not forward port `8000` directly to the internet. Keep the app bound to localhost and let Caddy handle public HTTPS.

## What You Need

- A home server that stays on.
- Docker Compose.
- Caddy.
- A domain or dynamic DNS hostname, such as `chat.yourdomain.com`.
- Router admin access.
- A DHCP reservation or static LAN IP for the home server, such as `192.168.1.50`.

If your ISP uses CGNAT, normal port forwarding will not work. Signs include your router WAN IP being different from the IP shown by `https://ifconfig.me`, or router WAN IPs in ranges like `100.64.0.0/10`, `10.0.0.0/8`, `172.16.0.0/12`, or `192.168.0.0/16`. In that case, use a tunnel such as Cloudflare Tunnel, Tailscale Funnel, or ask your ISP for a public IP.

## 1. Copy The App To The Server

On the home server, put the project somewhere stable:

```bash
sudo mkdir -p /opt/omnicore-connect
sudo chown "$USER":"$USER" /opt/omnicore-connect
```

Copy this repo into `/opt/omnicore-connect`.

Create the environment file:

```bash
cd /opt/omnicore-connect
cp .env.example .env
```

For public HTTPS hosting, keep these settings:

```env
APP_HOST=0.0.0.0
APP_PORT=8000
APP_DATA_DIR=/app/data
APP_COOKIE_SECURE=auto
APP_SESSION_TTL_SECONDS=1209600
```

`APP_COOKIE_SECURE=auto` is recommended for Cloudflare Tunnel, Cloudflare proxied DNS, Caddy, Nginx, and other reverse proxies. It marks session cookies as `Secure` when proxy headers show the browser is using HTTPS, but keeps local HTTP testing working.

If your public address starts with `http://`, set `APP_COOKIE_SECURE=false`. A `Secure` cookie is not sent over plain HTTP, which makes the app look logged in immediately after signup/login but then causes actions like creating servers, joining servers, profile edits, and avatar uploads to fail with "Sign in first."

## 2. Start OmniCore: Connect

```bash
cd /opt/omnicore-connect
docker compose -f deploy/compose.yaml up -d --build
```

Check it locally on the server:

```bash
curl http://127.0.0.1:8000/api/session
```

You should see:

```json
{"user":null}
```

## 3. Configure Caddy

Edit your Caddyfile, usually:

```bash
sudo nano /etc/caddy/Caddyfile
```

Use this, replacing the domain:

```caddyfile
chat.yourdomain.com {
  encode zstd gzip

  reverse_proxy 127.0.0.1:8000 {
    flush_interval -1
  }

  header {
    Strict-Transport-Security "max-age=31536000; includeSubDomains"
  }
}
```

Validate and reload:

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

## 4. Set DNS

At your domain/DNS provider:

- Create an `A` record for `chat.yourdomain.com`.
- Point it to your home public IPv4 address.
- If you have IPv6, optionally create an `AAAA` record pointing to the server/router IPv6 address.

If your public IP changes often, use dynamic DNS. Many routers support this directly.

## 5. Port Forward On Your Router

In your router admin page:

1. Give your home server a DHCP reservation, for example `192.168.1.50`.
2. Add a TCP port forward:
   - External port: `80`
   - Internal IP: your home server IP, for example `192.168.1.50`
   - Internal port: `80`
3. Add another TCP port forward:
   - External port: `443`
   - Internal IP: your home server IP
   - Internal port: `443`

Only forward `80` and `443`. Do not forward `8000`.

## 6. Firewall

On Ubuntu/Debian with UFW:

```bash
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
sudo ufw status
```

Keep SSH restricted if possible. For example, allow SSH only from your LAN or VPN.

## 7. Test From Outside Your Network

Use your phone on cellular data, not Wi-Fi, and open:

```text
https://chat.yourdomain.com
```

If it loads, create an account, create a server, copy the invite code, and send the URL plus invite code to someone else.

## How People Message You

1. You open `https://chat.yourdomain.com`.
2. You create an account.
3. You create a server/community.
4. You copy the invite code shown in the left panel.
5. Your friend opens the same URL, creates an account, joins with the invite code, and messages in `# general`.

## Backups

Stop the app before a simple file backup:

```bash
docker compose -f deploy/compose.yaml down
tar -czf omnicore-connect-backup.tgz data
docker compose -f deploy/compose.yaml up -d
```

Back up the `data/` folder regularly. It contains the SQLite database and message history.

## Updating The App

After copying new code to the server:

```bash
cd /opt/omnicore-connect
docker compose -f deploy/compose.yaml up -d --build
```

## Troubleshooting

- Domain does not load: check DNS, router forwarding, Caddy status, and firewall.
- Works on LAN but not cellular: likely port forwarding, ISP block, or CGNAT.
- HTTPS certificate fails: make sure ports `80` and `443` reach Caddy from the public internet.
- Chat loads but live messages lag: keep `flush_interval -1` in the Caddy reverse proxy block for server-sent events.
- Friends cannot join: they need both the public URL and the invite code from your server panel.
