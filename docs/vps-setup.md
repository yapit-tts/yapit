# VPS Setup Guide

Fresh VPS setup for Yapit production. No Dokploy - Docker Swarm + Traefik + Cloudflare.

## Architecture

```
GitHub Actions (CI)
    ↓ build + push images to ghcr.io

Local (deploy)
    ↓ make prod-env && make deploy
    ↓ SSH via Tailscale → docker stack deploy

Cloudflare (edge SSL)
    ↓ proxies traffic
    ↓ origin cert validation

VPS (Hetzner)
    ├── Docker Swarm (single node)
    ├── Traefik (reverse proxy, Cloudflare origin cert)
    └── Services: gateway, frontend, kokoro-cpu, postgres, redis
```

## VPS Details

- **Provider:** Hetzner (Falkenstein `fsn1`, server name `yapit-prod-3`, tailnet name `yapit-prod`)
- **Type:** CX33 (4 vCPU, 8 GB RAM, 80 GB SSD). Hetzner's cost-optimized CX plans are often out of stock; the API's `server_types` endpoint says per location when one is orderable.
- **Domain:** yapit.md
- **Address:** scripts reach the VPS as `VPS_HOST=yapit-prod` (from `.env`), which the `yapit-prod` ssh alias in the dotfiles (`nix/home/common.nix`) maps to the Tailscale IP. The external workers connect by IP too: `WORKER_REDIS_URL` in `.env.sops` holds `redis://<tailscale-ip>:6379/0`, because pc runs Tailscale with `--accept-dns=false` and its containers cannot resolve MagicDNS names. The public IP is referenced only by the three Cloudflare A records.
- **OS:** NixOS since 2026-12-17. The whole host is `nixosConfigurations.yapit-prod` in max's [dotfiles flake](https://github.com/MaxWolf-01/dotfiles): `nix/nixos/yapit-prod/configuration.nix`, on top of `nix/nixos/hetzner-vps.nix`, which it shares with Jarvis's server. Swap, Docker and its daemon settings (log rotation, `no-new-privileges`, which Swarm needs because it ignores per-service `security_opt`), sshd, the host firewall and the firewall sync timer are declared there; a change to them is a commit there and `deploy yapit-prod`, never an edit on the box. Anyone self-hosting needs only a Linux host with Docker: the sections from Swarm on apply to any of them.

**Deploy log:** `/opt/yapit/deploys.log` on the VPS. Every `deploy.sh` run appends one line to it, from whichever checkout or machine ran it; `report.sh` reads it under DEPLOYS, whose heading in that script says what a line holds.

**Backups:** no Hetzner backups. max's laptop backs the VPS up daily to rsync.net with restic (`yapit-rsyncnet` timer in the dotfiles: `backup/sshfs_backup.sh`, which first runs `backup/yapit_stage.sh` on the VPS to dump both databases and the SQLite caches into `/opt/yapit/backup/current`). The audio cache is left out; it refills from synthesis.

## Initial Setup

A new server is installed from the flake with nixos-anywhere, which wipes its disk: everything under `/opt/yapit` and in the Docker volumes moves off it first and back afterwards.

### 1. Initialize Swarm + Network

```bash
docker swarm init --advertise-addr <public-ipv4>  # the box has a Tailscale IP too, so swarm asks which
docker network create --driver overlay --attachable yapit-network
```

### 2. Create Directories

```bash
mkdir -p /opt/yapit/traefik/dynamic /opt/yapit/traefik/certs /opt/yapit/deploy
```

### 3. Tailscale, then the firewall

`firewall-1` has no port 22, so a new server is created without it and gets it only once Tailscale ssh works. The flake runs Tailscale with `--accept-dns=false`; a fresh node logs in once (an install that carries over `/var/lib/tailscale` is already the same node):

```bash
tailscale up --hostname=yapit-prod --advertise-tags=tag:server
```

`tailscale up` prints a login URL. The tailnet has Tailnet Lock on, so the new node stays locked out after login until a node with a trusted key (max's laptop) signs it: `tailscale lock status` on the new node prints the `tailscale lock sign …` command to run there. `tag:server` disables key expiry. If the name `yapit-prod` is still held by the old server, Tailscale assigns `yapit-prod-1` and keeps it; rename the machine in the admin console.

Then attach `firewall-1` to the server (Hetzner console or `hcloud firewall apply-to-resource`); the firewall sync timer starts with the system (see Firewall below).

## Cloudflare Setup

**Important:** We use Cloudflare Origin Certificates (not Let's Encrypt) because Cloudflare proxies traffic and ACME HTTP-01 challenge doesn't work through the proxy.

### 1. Create Origin Certificate

In Cloudflare Dashboard → SSL/TLS → Origin Server → Create Certificate:
- Generate private key with Cloudflare
- Hostnames: `*.yapit.md`, `yapit.md`
- Validity: 15 years

Save both certificate and private key.

### 2. Upload to VPS

```bash
# Create cert files on VPS
cat > /opt/yapit/traefik/certs/origin.crt << 'EOF'
<paste certificate here>
EOF

cat > /opt/yapit/traefik/certs/origin.key << 'EOF'
<paste private key here>
EOF

chmod 600 /opt/yapit/traefik/certs/origin.key
```

### 3. Set Cloudflare SSL Mode

Cloudflare Dashboard → SSL/TLS → Overview → **Full**

Use "Full" (not "Full strict") with Origin Certificates.

## Traefik Setup

Traefik runs beside the Swarm stack as its own Compose project, `edge`, because it publishes ports 80 and 443 on the host. Its files are in `docker/traefik/` and live on the VPS in `/opt/yapit/traefik/`:

| File | Purpose |
|------|---------|
| `compose.yml` | Traefik and the socket proxy it reads Swarm through |
| `traefik.yml` | Static config: providers, entrypoints, access log |
| `dynamic/certs.yml` | The origin certificate and the client certificate Cloudflare must present |
| `certs/` | `origin.crt`, `origin.key`, `aop-ca.crt` (on the VPS only) |

Traefik runs as uid 65532 with every capability dropped and a read-only filesystem, and never sees Docker's socket: `socket-proxy` holds it and answers only the read calls Traefik's Swarm provider makes (services, tasks, networks, nodes). `origin.key` must be readable by that group:

```bash
chown root:65532 /opt/yapit/traefik/certs/origin.key && chmod 640 /opt/yapit/traefik/certs/origin.key
```

The `default` TLS option name is special in Traefik: it applies to all routers, with no per-router labels. Its `clientAuth` block is Authenticated Origin Pulls (mTLS): only connections presenting a client cert signed by our CA are accepted. See [[security]] for why.

The file provider hot-reloads `dynamic/` (`watch: true`). A change to `traefik.yml` needs the container recreated, since `up -d` alone leaves a running container on the old file:

```bash
scp docker/traefik/traefik.yml yapit-prod:/opt/yapit/traefik/
ssh yapit-prod 'cd /opt/yapit/traefik && docker compose -p edge -f compose.yml up -d --force-recreate traefik'
```

Recreating drops the open connections and refuses new ones for the few seconds Traefik takes to start.

### Upload timeouts

An upload may take up to 15 minutes to arrive: the `readTimeout` of the `websecure` entrypoint. That is a 100 MB PDF (nginx's `client_max_body_size`) at about 1 Mbit/s. Traefik's `readTimeout` bounds the whole request, body included, and its default of 60 s cut slow uploads off with a 502 before they reached nginx. Traefik offers no timeout on a silent body alone, so every hop on the path is set up so that 15 minutes is the only total bound:

| Hop | What bounds an upload |
|-----|-----------------------|
| Cloudflare | Buffers the whole body of `/api/v1/documents/prepare/upload` before sending it on, by the dashboard Configuration Rule "Buffer document uploads" (`http.request.uri.path eq "/api/v1/documents/prepare/upload"`, Request Body Buffering = Full). Its 125 s Proxy Read Timeout runs from the start of the request, so without the rule an upload taking over about two minutes gets a 524 while the body is still streaming. The rule exists only in the dashboard |
| Traefik | `readTimeout: 15m`, the whole request |
| nginx | `client_body_timeout` 60 s (default) between two reads of the body; buffers the whole body before passing it on |
| uvicorn | Receives the body from nginx at local speed |

An upload that stops sending is given up by nginx after 60 s, but Traefik holds the client's connection until its `readTimeout`, so a silent connection costs Traefik 15 minutes at most. Only Cloudflare can open one: port 443 takes Cloudflare's IPs and Authenticated Origin Pulls alone.

`scripts/slow_upload_check.py` runs Traefik and nginx with these configs in Docker and sends a throttled or stalled upload through them.

### Start Traefik

```bash
scp docker/traefik/compose.yml docker/traefik/traefik.yml yapit-prod:/opt/yapit/traefik/
scp docker/traefik/dynamic/certs.yml yapit-prod:/opt/yapit/traefik/dynamic/
ssh yapit-prod 'cd /opt/yapit/traefik && docker compose -p edge -f compose.yml up -d'
```

**Notes:**
- Traefik is pinned to `v3.6`, not `latest`, so recreating the container cannot cross a minor version.
- `socket-proxy` is pinned by digest: its project publishes only floating tags.

## Security Hardening

### SSH

Key only, root by key, no X11 forwarding: `services.openssh` in the dotfiles' `hetzner-vps.nix`.

### Firewall

**Two layers:** the Hetzner Cloud Firewall in front, and the host's own behind it, so one wrong Hetzner rule opens nothing.

**Hetzner Cloud Firewall (`firewall-1`)** — managed automatically by `scripts/sync-cf-firewall.sh` (hourly timer). Do not hand-edit rules in Console — the next run overwrites them.

| Port | Source | Description |
|------|--------|-------------|
| 80 | Cloudflare IPs only | HTTP |
| 443 | Cloudflare IPs only | HTTPS |
| ICMP | 0.0.0.0/0 | Ping |

SSH is Tailscale-only — no public port 22. Hetzner emergency console is the fallback if Tailscale goes down.

Script: fetches CF IPs from `api.cloudflare.com/client/v4/ips`, validates, atomic replace via `hcloud`. Alerts by email on failure (ALERT_* variables in the env file; header of the script has the list).

VPS paths:
- Script: `/opt/yapit/sync-cf-firewall.sh` (synced automatically by `deploy.sh`)
- Env (token, firewall name, ALERT_* email settings): `/opt/yapit/.env.firewall` (mode 600). The token is `_HCLOUD_TOKEN` in `.env.sops`.
- Log: the journal, `journalctl -u sync-cf-firewall`
- Schedule: `sync-cf-firewall.timer`, hourly, declared in the dotfiles flake; deploy.sh only syncs the script

**Host firewall:** NixOS's firewall drops everything arriving on the public interface, with `tailscale0` trusted. Docker's published ports bypass it, so a second filter in Docker's `DOCKER-USER` chain (the dotfiles' `nix/nixos/docker-public-filter.nix`) lets only 80 and 443 reach a container from the public interface. Redis and Swarm's other published ports answer on the tailnet alone.

## Gotchas

### API routes have `/api` prefix in prod

Code defines routes as `/v1/...` but in prod they're served at `/api/v1/...`:
- Dev: `http://localhost:8000/v1/documents/text`
- Prod: `https://yapit.md/api/v1/documents/text`
- WebSocket: `wss://yapit.md/api/v1/ws/tts`

This is handled by `VITE_API_BASE_URL=/api` in `frontend/.env.production`. When scripting against prod, always include the `/api` prefix.

### Nginx reverse proxy: separate blocks for HTTP and WebSocket

Frontend nginx (`frontend/nginx.conf`) has two `/api` location blocks:
- `location /api/v1/ws/` — WebSocket proxy. `proxy_pass http://gateway/v1/ws/;` (the `/v1/ws/` suffix is required for correct path stripping). Hardcoded `Connection "upgrade"`, `proxy_buffering off`, 300s read/send timeout.
- `location /api/` — HTTP API proxy. `Connection ""` for upstream keepalive, 90s read timeout.

nginx longest-prefix matching means `/api/v1/ws/tts` hits the WS block (12 chars) over the HTTP block (5 chars). Read `frontend/nginx.conf` before touching proxy routing.

**uvicorn keepalive:** `--timeout-keep-alive 65` in `gateway/Dockerfile` must exceed nginx's upstream `keepalive_timeout` (60s default). If uvicorn's timeout is shorter, nginx reuses dead connections → intermittent 502s.

### Finding a user's ID

`SELECT id FROM useraccount WHERE email = '<email>'` (emails are stored lowercased).

### Docker Swarm cannot bind ports to specific IPs

Swarm **fundamentally cannot** bind published ports to specific host IPs — not with short syntax, not with long syntax, not with `mode: host`. The `host_ip` field is a Compose Specification v2 feature not supported by Swarm.

Both of these bind to `0.0.0.0` (all interfaces):
```yaml
# Short syntax - IP is silently ignored
ports:
  - "<tailscale-ip>:6379:6379"

# Long syntax with mode: host - still binds to 0.0.0.0
ports:
  - target: 6379
    published: 6379
    mode: host
```

**Security model:** the host's `DOCKER-USER` filter and the Hetzner firewall both keep these ports off the public interface (Firewall, above); workers reach them over Tailscale.

### Container IP caching after redeploy

Traefik/nginx can cache container IPs. After redeploy, you might get 502 errors even though containers are healthy. Usually resolves after a minute, or restart Traefik.

### Docker Swarm env_file not re-read on update

`docker stack deploy` and `docker service update --force` do NOT re-read `env_file:` - env vars are baked in at initial deployment.

**To change an env var:**
```bash
docker service update --env-add VAR_NAME=new_value service_name
```

Or remove and redeploy the entire stack.

### Swarm image pruning

`docker image prune -af` doesn't work in Swarm — all pulled `:latest` digests are considered "in use" by service specs. After each deploy, `scripts/prune-images.sh` removes every image no running container uses, third-party images included; `ssh "$VPS_HOST" bash -s -- --dry-run < scripts/prune-images.sh` lists what it would remove.

### Upgrading a database image

A deploy that moves a database pin stops that database (`stop-first`), and a gateway deployed in the same run can start while it is down and be rolled back. Ship a database bump in a deploy with no new gateway image. After a TimescaleDB bump ([[dependency-updates]]), update the extension:

```bash
ssh root@yapit-prod 'docker exec $(docker ps -qf name=yapit_metrics-db) psql -X -U metrics -d metrics -c "ALTER EXTENSION timescaledb UPDATE"'
```

### TimescaleDB dumps restore only into their own version

`pg_restore` of a TimescaleDB dump fails with a catalog version mismatch on any other TimescaleDB version. Restore on the dump's version (`timescale/timescaledb:<version>-pg16`, between `timescaledb_pre_restore()` and `timescaledb_post_restore()`), then start the pinned image on the same volume and update the extension as above.

## Cloudflare Zone

**Zone ID:** `e307c22342c2d1dada1d4d45da3e1bce`

## DNS Records (Cloudflare)

Create A records pointing to the VPS public IP (proxied):
- `yapit.md`

The `CLOUDFLARE_API_TOKEN` in `.env.sops` can read DNS records but not edit them, so moving them to a new server is done in the Cloudflare dashboard.

(`www.yapit.md` and `api.yapit.md` also exist and point at the same IP, but Traefik only routes `yapit.md`, so the others return 404 at the origin.)

## Docker Compose Labels

Routers **must** have `tls=true` label when using Cloudflare origin certs:

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.http.routers.myservice.rule=Host(`example.yapit.md`)"
  - "traefik.http.routers.myservice.entrypoints=websecure"
  - "traefik.http.routers.myservice.tls=true"  # Required!
  - "traefik.http.services.myservice.loadbalancer.server.port=8000"
```

Without `tls=true`, the router won't match HTTPS requests.

## Database Seeding (One-Time)

After first deploy, run `seed_database()` once via `docker exec` on the gateway container. See `yapit/gateway/seed.py` for the function and `yapit/gateway/db.py` for session creation.

Seeds: TTS models, voices, document processors, subscription plans. Voice sync runs automatically on every startup — no need to re-seed for voice changes.

## Auth Setup

The gateway signs people in itself ([[auth]]); nothing needs setting up after a deploy. What it needs from config:

- `APP_URL=https://yapit.md` in `.env.prod`.
- `PROD_SMTP_HOST`, `PROD_SMTP_PORT`, `PROD_SMTP_USERNAME`, `PROD_SMTP_PASSWORD` and `PROD_SMTP_SENDER` in `.env.sops`: Resend's SMTP credentials, port 587.
- `PROD_GOOGLE_CLIENT_ID`, `PROD_GOOGLE_CLIENT_SECRET`, `PROD_GITHUB_CLIENT_ID` and `PROD_GITHUB_CLIENT_SECRET` in `.env.sops`. A provider whose id is empty has no button on the sign-in page.
- In each provider's OAuth app, the redirect URI `https://yapit.md/api/v1/auth/oauth/{google,github}/callback`. The GitHub app allows only one callback URL.

The gateway refuses to start while any of these `.env.sops` entries is missing; an empty value is fine.

A failed auth mail is an ERROR in the gateway log (`Auth email to an address at … failed`), which the daily report flags.

## Operations

### Service status

```bash
ssh root@yapit-prod "docker service ls"
ssh root@yapit-prod "docker service ps yapit_gateway --no-trunc"
ssh root@yapit-prod "docker service logs yapit_gateway --tail 100"
```

### Database access

**NOT `postgres`!** Prod uses `yapit_prod` for BOTH user AND database:

```bash
# Interactive psql
ssh root@yapit-prod 'docker exec -it $(docker ps -qf "name=yapit_postgres") psql -U yapit_prod yapit_prod'

# One-off query
ssh root@yapit-prod 'docker exec $(docker ps -qf "name=yapit_postgres") psql -U yapit_prod yapit_prod -c "SELECT count(*) FROM document;"'
```

### Rollback

```bash
ssh root@yapit-prod "docker service rollback <service>"  # e.g. yapit_gateway
```

This takes one service back exactly one deploy, to the image digest and config it had before the last one; a second run returns it to the newer deploy.
The gateway cannot go back past a deploy that migrated the database: the older image does not know the new revision and fails at startup.
`deploy.sh` cannot restore an older deploy: `docker-compose.prod.yml` names every yapit image `:latest`, and no deploy records the digests it ran.

### Traefik Recovery

```bash
ssh yapit-prod 'cd /opt/yapit/traefik && docker compose -p edge -f compose.yml ps'
ssh yapit-prod 'cd /opt/yapit/traefik && docker compose -p edge -f compose.yml up -d'
ssh yapit-prod 'docker logs traefik --tail 50'
```

A 404 on every route with `403 Forbidden` in Traefik's log means `socket-proxy` refuses a call the Swarm provider needs; the calls it allows are the `environment` of `socket-proxy` in `compose.yml`.

### Debug Traefik

Set `api: {insecure: true, dashboard: true}` in `traefik.yml`, add `"127.0.0.1:8080:8080"` to Traefik's `ports` in `compose.yml`, recreate it (`up -d`), then `curl http://localhost:8080/api/http/routers` on the VPS. Revert both afterwards.

## Files

| File | Purpose |
|------|---------|
| `docker-compose.prod.yml` | Stack definition with Traefik labels |
| `scripts/deploy.sh` | Deploy to VPS via Tailscale SSH |
| `.env.prod` | Non-sensitive config (committed) |
| `.env.sops` | Encrypted secrets |
| `docker/traefik/` | Traefik's Compose project and config, copied to `/opt/yapit/traefik/` |
| `/opt/yapit/traefik/certs/` | Origin cert + key + AOP CA cert (on VPS) |
