
## Project Overview

Yapit TTS - Open-source text-to-speech platform for reading documents, web pages, and text.

**GitHub**: https://github.com/yapit-tts/yapit (public)
**CLI**: `../yapit-cli/` ([GitHub](https://github.com/yapit-tts/yapit-cli), [PyPI](https://pypi.org/project/yapit/)) — `uvx yapit` for markdown export, document creation from URLs/files

### Core

- `docs/architecture.md` has mermaid diagrams of the overall architecture and sequence flows.
- [[tts-flow]] — Audio synthesis pipeline: WebSocket protocol, Redis queues, pull-based workers, caching. Read for TTS bugs, latency issues, worker scaling.
- [[document-processing]] — How content becomes blocks: input paths (text/URL/file), Gemini extraction, YOLO figure detection, markdown parsing, block splitting. Read for document upload bugs, extraction failures, rendering issues.
- [[frontend]] — React architecture, component hierarchy, chrome devtools MCP workflows. Read for UI work, frontend debugging.
- [[features]] — User-facing capabilities: sharing, JS rendering, etc.

### Operations

- [[migrations]] — Alembic workflow, MANAGED_TABLES filter, seed data. Read before any DB schema changes.
- [[vps-setup]] — Production server config, Traefik, nginx reverse proxy routing, debugging. **READ BEFORE ANY SSH/prod commands** (DB creds, container names, security rules). Read for prod issues or nginx config changes (`frontend/nginx.conf`).
- [[infrastructure]] — Docker compose structure (base/dev/prod layers), worker services, config change checklist. Read for deployment issues or adding services.
- [[ci]] — GitHub Actions pipeline (~10 min), integration test setup, workflow dispatch options, debugging failures. Read when CI breaks or when changes might affect it (Dockerfiles, compose, Makefile, env files, project structure, test setup).
- Shipping: pushing `main` builds and publishes the changed images to ghcr and leaves prod as it is. Prod moves only on `make prod-env && make deploy` (`scripts/deploy.sh`), which runs whatever `:latest` ghcr holds, so deploy after the push's build jobs have finished. Each deploy run appends a line to `/opt/yapit/deploys.log` on the VPS: what was deployed, what the gateway image reports, and whether it shipped.
- What's new: a feature a reader would want to hear of, a thing they can now do, ships with an entry in `frontend/src/whatsNew.ts`, which a row in the sidebar tells every reader of until they have seen it. One worth showing off also gets a `banner`, a card on the start page with a picture: a thing a reader can see or play with, a few times a year at most. Write it for people who read with yapit: no file, flag, version or fix. Fixes, speed-ups and security notes go in `CHANGELOG.md` alone, except a security note selfhosts have to act on, which is an entry with `only: "selfhost"`.
- [[env-config]] — Secrets management, .env files, sops encryption.
- [[dev-setup]] — **READ BEFORE TESTING.** Test commands, fixture gotchas, uv/pyproject structure. Tests WILL fail without proper env setup.
- [[dependency-updates]] — Version-specific gotchas, license checking. Always read before updating/adding any dependencies.
- [[metrics]] — TimescaleDB pipeline, event types, dashboard, health reports, sign-up and return stats (`make user-stats`). Read when adding/modifying metrics.
- [[logging]] — Loguru JSON logging configuration.

**Testing:** You can claim "all tests pass" if and only if `make test-local` passes (after `make dev-cpu` if you made backend changes).

### Other domains

- [[auth]] — Sign-in, sessions, API tokens, CSRF Origin check, anonymous users, account deletion, multi-user selfhost, the users migrated from Stack Auth. Read for any login, 401/403, user-account or SMTP work.
- [[stripe-integration]] — Token-based billing, waterfall consumption, Stripe SDK gotchas, webhook handling. Read for billing bugs, subscription issues.
- [[web-bot-auth]] — The fetcher as a Cloudflare Verified bot: user agent, robots.txt, request signatures, the key directory, the signing key, the drafted application. Read for any page-fetching change or a site that blocks yapit.
- [[security]] — SSRF (Smokescreen proxy), auth trust boundaries, anonymous sessions, frontend XSS architecture, infrastructure hardening, billing security. Read for any security-related work.
- [[licensing]] — Dependency license checking.

### Notes for distill agents

- Upon any metrics/logging changes, update the monitoring agent prompt in `scripts/report.sh`.
- Besides the notes linked above, keep `docs/architecture.md`, `README.md`, etc. up to date.

### Public docs, private tracker

- `docs/` is public, like the rest of this repo: the notes above live there. Anything private (business, legal, pricing, user data, prod credentials) goes to `agent/private/` instead.
- `agent/` is the agent repo: a private git repo of its own (branch `yapit` of `MaxWolf-01/agent-repos`), which this repo ignores. It holds the tickets, research and handoffs; commit there with `git -C agent`. The mx `tracker` skill has the conventions.

## Development

- **ALWAYS ask user before stopping/restarting Docker services** — they may be actively testing
- **Backend changes require restart** — If you modify backend Python code, tell user: "Backend code changed - please restart with `make dev-cpu`"
- Running integration tests / "validating everything still works" makes no sense if you applied backend changes, without running make dev-cpu to rebuild it first.
- Unit tests work without restarting the gateway. Run `make test-unit` for the full suite or `uv run pytest tests/path/to/test.py` for specific files.
- If you can debug something without ssh access, e.g. by running make sync-logs and inspecting the logs and metrics locally, do that instead: it is faster.
- NEVER push in the same Bash tool call as git committing. Generally, NEVER push on your own except being explicitly told to push.
- The pre-commit hook runs ruff (lint + format), ty type checks, and frontend build — no need to run these separately right before committing.
- **Anonymous auth for API testing** (selfhost/dev): `curl -H "X-Anonymous-ID: test123" -H "X-Anonymous-Token: $(python3 -c "import hmac,hashlib; print(hmac.new(b'change-me-to-a-random-string', b'test123', hashlib.sha256).hexdigest())")" http://localhost:8000/v1/...` — the secret is `ANONYMOUS_SESSION_SECRET` from `.env.selfhost`.

## Production

Read production whenever it helps: logs, `docker exec` and SELECTs included. A step that changes something there (a restart, a file, a row) is weighed first.

## Codebase Orientation

`tre` for code structure, `mx` for knowledge navigation — don't mix them.

- **Code:** `tre` scoped to relevant dirs (`tre frontend`, `tre yapit`). Full repo is too noisy.
- **Knowledge:** `mx explore <topic> yapit` or `mx search "<question>" -v yapit`. Don't `tre` the `agent/` dir (unless you want to read hundreds of filenames).
- **Recent activity:** `git log --oneline -30`

## Memex

Vault: `yapit` (configured for project root). Semantic search + wikilink navigation.

Don't delegate reading knowledge files.

## Coding Conventions

- No default values in Settings class - all configs and defaults in `.env*` files only - single source of truth.
- **Naming**: Prefer names that describe what something *is* over internal jargon.
- Follow existing patterns in codebase 
- **No architectural discussions in code comments** - these should be resolved and clear long before code is written - and documented (by the distillation agent) AFTER the code is done and tested.
- **No useless comments**: Don't add inline comments that restate what code does, don't add untested metrics/claims, don't add "LLM-style" explanatory comments. Comments should only explain non-obvious "why" - if you feel a comment is needed, the code probably needs refactoring instead.
- **Backwards compatibility is NEVER an issue** - This is a rapidly evolving codebase. Don't preserve old approaches alongside new ones. Replace, don't accumulate. If old code needs updating to match new patterns, update it. If old endpoints/configs are superseded, delete them.
- **Critical logic requires edge case analysis first** — For billing, security, data integrity, and other high-stakes code: list edge cases before implementing. Write out "what if user does X then Y" scenarios. The implementation is usually straightforward once scenarios are clear; the bugs come from not thinking through all paths.
- Test API assumptions before implementing features that depend on them.
- **Before updating dependencies**, read [[dependency-updates]] — there are version constraints and gotchas that will break prod if ignored.
- Never use git add -u or git add . — we work with many parallel agents in the same repo.
- "[skip tests]" anywhere in the commit message can be included to avoid running tests in ci (takes 10mins). use it *only* if something needs to be pushed quickly.

