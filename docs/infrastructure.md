# Infrastructure

How the system is built, deployed, and configured.

## Architecture

```
GitHub Actions (CI)
    → Tests + build images → ghcr.io

Local (deploy)
    → make prod-env && make deploy
    → SSH via Tailscale → docker stack deploy

Cloudflare (edge SSL)
    → Traefik (reverse proxy)
    → Docker Swarm services
```

See [[ci]] for the pipeline, [[vps-setup]] for server details, [[env-config]] for secrets.

## Docker Compose

**Prefer `docker exec` for ad-hoc commands.** `docker compose exec` parses all compose files first — fails on unset env vars (e.g., `KOKORO_CPU_REPLICAS`). `docker exec yapit-postgres-1 psql ...` bypasses compose entirely.

Compose files — **prod is standalone, not an overlay on base**:

- `docker-compose.yml` — Base services, used by dev and selfhost (NOT prod)
- `docker-compose.dev.yml` — Dev overrides, layered on base via `-f`
- `docker-compose.prod.yml` — **Standalone** production file for `docker stack deploy`. `make deploy` passes `--prune`, so a service deleted from this file is removed from prod on the next deploy, and the deploy's image cleanup then deletes its image from the VPS. Duplicates service definitions with Swarm-specific config (Traefik labels, image refs, deploy constraints). Changes to base compose do NOT propagate to prod — both files must be updated independently.
- `docker-compose.selfhost.yml` — Self-hosting overlay on base (Alembic migrations, no billing, no SOPS)
- `docker-compose.worker.yml` — External GPU workers (connects to prod Redis via Tailscale). A worker host failing the deploy with `unresolvable CDI devices nvidia.com/gpu=all` has an nvidia kernel module older than the userspace driver its last NixOS switch installed, so the CDI generator found no working NVML and wrote no spec — the host needs a reboot, not a regenerated spec.

### External workers

`make deploy` updates the workers on each host in `WORKER_HOSTS` over ssh, as max, by calling `sudo -n yapit-workers-update <service>...` with `WORKER_REDIS_URL` on stdin.
That root-owned command pulls the services' `:latest` images and recreates the containers that changed, and max's account can run it without standing root there.
It comes from `nix/nixos/yapit-workers.nix` in max's [dotfiles flake](https://github.com/MaxWolf-01/dotfiles), which a new NixOS worker host imports.

The command runs the `docker-compose.worker.yml` pinned in that module by commit and hash, readable on the host at `/etc/yapit/docker-compose.worker.yml`.
A change to the compose file reaches a host in three steps: push it here, move the module's `url` and `hash` to that commit, and `nswitch` on the host.
Until then a deploy leaves the host as it is.

A deploy that could not update a host finishes, is logged and mailed as `shipped-workers-behind` with the host and the reason, and exits nonzero.
Once the cause is fixed, another `make deploy` updates the host.

### Self-Hosting

`make self-host` runs the base services with the selfhost overlay. With `AUTH_ENABLED=false` (the `.env.selfhost.example` default) the gateway answers every request as the static `SELFHOST_USER`, with all features unlocked. With `AUTH_ENABLED=true` and `SMTP_*` set, the same services serve several people, who sign in by email; [[auth]] has the setup.

Metrics DB is profiled (`metrics`) — graceful fallback on connection failure. `make dev-cpu` turns the profile on.

Self-hosting uses **Alembic** for schema migrations (same as production), not SQLAlchemy's `create_all()`. A one-time baseline migration (all `IF NOT EXISTS`/`IF EXISTS`) bridges legacy databases. On startup, legacy DBs are auto-detected and stamped.

**Worker replicas** configured via env vars (`KOKORO_CPU_REPLICAS`, `YOLO_CPU_REPLICAS`) in the base compose file, set in `.env.{dev,prod}`.

## Image Storage

Extracted images (from Gemini+YOLO) stored via `ImageStorage` abstraction (`yapit/gateway/storage.py`):

- **Local** (`image_storage_type=local`) — Filesystem at `/data/images/`, served by gateway API. Default for dev/self-hosting.
- **R2** (`image_storage_type=r2`) — Cloudflare R2 bucket, served via CDN (images.yapit.md). Used in prod.

Images keyed by document `content_hash`. Deleted when last document with that hash is deleted.

## Cloudflare

Zone: `yapit.md` (ID: `e307c22342c2d1dada1d4d45da3e1bce`). Free plan. DNS Setup: Full (Cloudflare nameservers).

### API Access

`CLOUDFLARE_API_TOKEN` in `.env.prod` (sops-encrypted). Bearer token with "Read all resources" + explicit "Zone → Cache Rules → Read". Available after `make prod-env`.

**Analytics:** CF deprecated the REST analytics endpoint; all analytics go through the GraphQL API (`https://api.cloudflare.com/client/v4/graphql`). Run `uv run scripts/cf_analytics.py` for a dashboard summary (traffic, cache, errors, paths, countries, DNS, hourly). Supports `--hours`, `--section`, `--json`.

**Free plan GraphQL limitations:** `edgeResponseContentTypeName`, `firewallEventsAdaptiveGroups`, and `coloCode` require a paid plan. The content type breakdown and per-datacenter breakdowns visible in the CF dashboard are not available via API on free. `httpRequestsAdaptiveGroups` queries are limited to 24h windows.

**Dataset discrepancy:** `httpRequests1dGroups` and `httpRequestsAdaptiveGroups` can disagree on status code counts. For Mar 4 2026, `1dGroups` reported 0 x 504 while `adaptiveGroups` reported 91. Always use `adaptiveGroups` for accurate status code analysis — `1dGroups` is the legacy sampled dataset.

### Cache Rules

One rule: matches `https://yapit.md/api/v1/audio/*` with `cache: true`, `edge_ttl: bypass_by_default` (respects origin `s-maxage`), `browser_ttl: respect_origin` (passes through origin `max-age`). See [[tts-flow]] for audio caching details.

**Gotcha — zone-level `browser_cache_ttl`:** Set to 14400 (4h). When a cache rule does NOT set its own `browser_ttl`, CF rewrites the origin's `max-age` to this zone default. This silently changes `max-age=0` to `max-age=14400`. Always set `browser_ttl: respect_origin` on cache rules where origin headers matter.

### Early Hints subrequests

Cloudflare analytics count its own internal subrequests beside end users' requests. The `earlyHintsCache` ones answer 504 on every Early Hints cache miss, with `originResponseStatus: 0`, and never reach the origin ([Cloudflare](https://developers.cloudflare.com/cache/advanced-configuration/early-hints/)). In the week to 2026-12-11 they were 1,054 of the 1,066 origin-unreachable 504s; end users saw 12 in 8,857 requests.

`cf_analytics.py` therefore filters every HTTP query to `requestSource: "eyeball"` and shows the subrequests as one labelled line. Any query of your own needs the same filter; `httpRequests1dGroups` cannot take it.

### Observability Gaps

**Traefik:** JSON access logs available via `docker logs traefik`. Fields: `DownstreamStatus`, `Duration` (ns), `OriginDuration`, `ServiceName`, `RequestPath`. Not exported; `proxy_diagnostics.py` streams them over ssh and summarizes.

**CF ↔ origin connectivity:** No direct probe. The Hetzner firewall blocks non-CF traffic on 80/443, so external uptime monitors (UptimeRobot etc.) only test the CF path, not origin directly. The `originResponseStatus` field in CF GraphQL is the best proxy for now.

### Zone Settings

**Enabled:** Always use HTTPS, TLS 1.3, 0-RTT Connection Resumption, Automatic HTTPS Rewrites, Opportunistic Encryption, HTTP/2, HTTP/3, HTTP/2 to Origin, Web Analytics (RUM).

**Minimum TLS Version:** 1.2 (not 1.3 — non-browser clients like Stripe webhooks, curl, monitoring tools may not support 1.3).

**Deliberately disabled:** Rocket Loader (breaks React SPAs — defers all JS, but the SPA *is* JS), Bot Fight Mode (can't be customized, silently challenges API/WebSocket traffic with no alerting), Speed Brain.

**Early Hints** is on at the edge: the analytics record its subrequests (see Early Hints subrequests above). nginx sends no `Link: rel=preload` headers, so it hints nothing.

**HSTS:** Set via nginx, not Cloudflare. CF-level HSTS is redundant since all traffic passes through nginx. See [[security]] for header details.

**Email:** The gateway's sign-in mails go out through Resend (`send.mail.yapit.md`). DNS records: SPF (TXT on `send.mail`), DKIM (TXT on `resend._domainkey`), MX (on `send.mail`), DMARC `p=reject` (TXT on `_dmarc.yapit.md`). Cloudflare DMARC Management enabled for report dashboard.

## Config Change Checklist

When **adding or removing** config files or Settings fields, check ALL of these:

| What | Where to update |
|------|-----------------|
| Settings fields | `yapit/gateway/config.py` |
| Environment variables | `.env.dev`, `.env.prod`, `.env.template` |
| Docker volume mounts (dev) | `docker-compose.dev.yml` |
| Docker volume mounts (prod) | `docker-compose.prod.yml` |
| Deploy file transfers | `scripts/deploy.sh` (scp commands) |
| **Test fixtures** | `tests/yapit/gateway/api/conftest.py` |

**Critical:** When removing files/config, search the codebase for all references. Stale docker-compose mounts for deleted files cause Docker to create empty directories owned by root.

**Test fixtures:** The test conftest auto-loads `.env.dev` via python-dotenv. Only override what truly differs: testcontainer URLs, cache paths, disabled auth. If a field triggers API-key-dependent initialization (e.g., `ai_processor=gemini`), explicitly set it to None.

## Scripts

**Operations:**
- `disk-usage.sh` — Comprehensive disk report (volumes, caches, DBs, logs). Appends history to VPS.
- `document_storage.py` — Per-document storage breakdown (DB + images)
- `report.sh` — Weekly health diagnostics agent (`make report` runs it on demand). Runs Claude Code headless on the host with read-only tools; the script says what it may reach. Syncs prod data, runs analysis, saves to `~/logs/yapit-reports/`, notifies only on ⚠️ issues.

**Billing:**
- `stripe_setup.py` — Stripe IaC (products, prices, coupons, portal)
- `stripe_inspect.py` — Read-only Stripe config verification (portal config, subscriptions)
- `margin_calculator.py` — Profitability analysis
- `billing_reconciliation.py` — Diffs synthesis_complete vs billing_processed events per day. Pre-computed for the report agent.
- `test_clock_setup.py` — Stripe test clock for billing tests

**Users & Storage:**
- `guest_users.py` — Guest user storage audit, activity, idle days. `--inactive N` for TTL candidates.

**Monitoring:**
- `cf_analytics.py` — Cloudflare analytics via GraphQL, end-user requests only (traffic, cache, errors, DNS, hourly, 504 diagnostics, 5xx by hour and client IP)
- `proxy_diagnostics.py` — Traefik diagnostics from VPS container logs (latency, errors, slow requests)
- `gateway_log.py` — The synced gateway logs one record per line, and the span they cover
- `timescale_jobs.py` — Health of the metrics DB's TimescaleDB jobs, from the CSVs `make sync-metrics` exports

**Stress testing:**
- `stress_test.py` — TTS stress testing
- `stress_test_yolo.py` — YOLO stress testing with synthetic PDFs

## Releases

Makefile targets for tagging and publishing:
- `make release-patch/minor/major` — bump version, update CHANGELOG.md, commit + tag
- `make gh-release` — push tag + create GitHub release from changelog section
