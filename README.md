# OmniCore: Connect

A small Discord-style messaging MVP for a home server. It includes browser login, servers, invite-code joins, text channels, live chat, and persistent SQLite history.

## Architecture

The prototype is intentionally simple:

- Browser UI: static HTML/CSS/JavaScript served by the app.
- Backend: Python standard-library HTTP server with JSON APIs.
- Realtime: server-sent events per channel.
- Storage: SQLite in `data/app.sqlite3`.
- Auth: PBKDF2 password hashes, HttpOnly SameSite session cookies, and CSRF headers for mutations.

This is a good first milestone for a home server because it has very little operational surface area. When the app outgrows one process, the natural next version is FastAPI or Django, PostgreSQL, Redis pub/sub, WebSockets, object storage for uploads, and a TURN/SFU stack for voice.

## Run Locally

```powershell
python app.py
```

Open `http://127.0.0.1:8000`.

Try the MVP with two accounts in separate browsers or one normal window plus one private window. Create a server, copy its invite code from the left panel, join from the second account, and send messages in `# general`.

## API Shape

- `POST /api/signup`
- `POST /api/login`
- `POST /api/logout`
- `GET /api/session`
- `GET /api/servers`
- `POST /api/servers`
- `POST /api/servers/join`
- `POST /api/servers/{serverId}/channels`
- `GET /api/channels/{channelId}/messages`
- `POST /api/channels/{channelId}/messages`
- `GET /api/channels/{channelId}/events`

## Home Server Deployment

Recommended stack:

- Docker Compose for the app process.
- Caddy as the public reverse proxy with automatic HTTPS.
- SQLite volume at first; PostgreSQL later when you need multi-process scaling, backups with point-in-time recovery, or heavier analytics.
- Firewall exposing only ports `80` and `443` to the internet.
- Router port forwarding from `80/443` to the home server.
- DNS `A` or `AAAA` record pointing `chat.yourdomain.com` to your home IP.

Detailed guide: [docs/HOME_SERVER_DEPLOY.md](docs/HOME_SERVER_DEPLOY.md)

Setup outline:

1. Install Docker Engine and Caddy on the home server.
2. Copy `.env.example` to `.env` and keep `APP_COOKIE_SECURE=auto` for Cloudflare or another reverse proxy.
3. Start the app:

```bash
docker compose -f deploy/compose.yaml up -d --build
```

4. Copy `deploy/Caddyfile.example` into your Caddy config and replace `chat.example.com`.
5. Reload Caddy.
6. Back up `data/app.sqlite3`, `data/app.sqlite3-wal`, and `data/app.sqlite3-shm` while the app is stopped, or use SQLite's online backup command.

If the public site logs you in but every action says "Sign in first", the browser is not sending the session cookie back. Use `APP_COOKIE_SECURE=auto` when Cloudflare serves the site over HTTPS. If your address bar starts with `http://`, set `APP_COOKIE_SECURE=false` until you enable HTTPS.

## Expansion Path

- Direct messages: add `conversations`, `conversation_members`, and `conversation_messages`.
- Roles and permissions: add `roles`, `permissions`, `member_roles`, and check permissions in each mutation.
- File uploads: store metadata in SQLite/PostgreSQL and files in local object storage such as MinIO.
- Moderation: add audit logs, message deletion records, user timeouts, and invite controls.
- Voice chat: use WebRTC with a TURN server; add an SFU such as LiveKit or Janus when rooms need more than small peer groups.
- Scale-out realtime: replace in-memory subscribers with Redis pub/sub and run multiple backend workers.

## Tests

```powershell
python -m unittest discover -s tests
```
