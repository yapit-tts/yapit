# Dev Setup

READ THE `Makefile` — it documents all common commands/workflows.

## Quick Start

```bash
make install      # Python and frontend dependencies, pre-commit hook; run in every fresh checkout or worktree
make dev-cpu      # Start backend
cd frontend && npm run dev  # Start frontend separately
```

- Backend: `localhost:8000`
- Frontend: `localhost:5173`

## Key Points

- Use `make` commands, not raw `docker compose` — they handle env vars and build steps
- Backend code changes require container restart (`make dev-cpu`)
- Sign in at `localhost:5173/auth/sign-in`: with `SMTP_HOST` empty the sign-in email (link and code) is in the gateway log (`docker logs yapit-dev-gateway-1`)
- `make dev-token` prints an API token for `dev@example.com`, for curl and scripts
- See [[env-config]] for secrets management

## Testing

- `make test-local` — basic tests (no API keys needed)
- `make test` — full suite (needs API keys)
- `make test-serving` — what the frontend image's nginx answers to each kind of reader (needs docker); part of both of the above
- `make coverage` — unit tests with line and branch coverage of `yapit`, fails under 100%; `make coverage TESTS="tests/yapit/gateway/api/test_tts_queue.py"` measures those files alone, without the threshold
- `make check` — type checking (backend: ty, frontend: tsc + eslint)

**Running tests:** `uv run pytest tests/...` just works — `tests/conftest.py` auto-loads `.env.dev` via python-dotenv.

**Test types:**
- Unit tests (`tests/yapit/`) — testcontainers, no backend needed
- Integration tests (`tests/integration/`) — need `make dev-cpu` running

**Test architecture:** API tests use a session-scoped app (`tests/yapit/gateway/api/conftest.py`). Testcontainers, schema, and app state are created once. Between tests: DB rows deleted, Redis flushed, SQLite caches cleared. No seed data — tests create their own. Event loop is session-scoped (`pyproject.toml`). Billing test factories live in `test_billing_webhook.py`; `sync_subscription` is monkeypatched in endpoint tests.

## CI/CD

See [[ci]].

## Debugging

**When something breaks after backend changes, check container logs FIRST:**

```bash
docker logs yapit-gateway-1 --tail 200 2>&1 | grep -i "error\|exception\|traceback"
docker logs yapit-kokoro-cpu-1 --tail 200 2>&1 | grep -i "error\|exception"
```

This takes 5 seconds and catches most runtime failures (import errors, type errors, bad assumptions about external API data).

## Frontend (npm)

- **onnxruntime CUDA issue:** A plain `npm install` may fail with "CUDA 11 binaries not supported"; `make install` passes `--onnxruntime-node-install-cuda=skip`.

## Dependencies (uv)

**Project structure:** `pyproject.toml` has:
- `dependencies` — the full gateway stack (~25 packages: FastAPI, SQLModel, Redis, Stripe, etc.)
- `test` optional group — testing (pytest, testcontainers, websockets)
- `dev` optional group — development tools (pre-commit, tyro)

**Adding dependencies:**
```bash
uv add <package>~=<version>             # Backend deps (base)
uv add --optional test <package>~=<version>   # Test deps
uv add --optional dev <package>~=<version>    # Dev tools
```

**Common mistakes:**
- `uv add <package>>=<version>` → use `~=` for compatible releases
- `uv sync` without `--all-extras` → missing test/dev deps (`make install` passes it)

**Running Python:**
- Always use `uv run ...` or activate venv first
- Never bare `python` — it doesn't exist, use `uv run python`

## Config

- No default values in Settings class — all defaults in `.env*` files only
- When adding/removing config, follow the checklist in [[infrastructure]]
- Test workflow defined in `.github/workflows/`
