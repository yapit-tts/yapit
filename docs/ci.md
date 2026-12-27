# CI

Workflow: `.github/workflows/deploy.yml`

`.github/workflows/defuddle-bump.yml` runs separately, on PRs that change the pinned defuddle version; [[dependency-updates]] describes it.

## Pipeline

On push to `main`:
1. **Change detection** — `dorny/paths-filter` determines which images need rebuilding
2. **Tests** (parallel) — lint, unit, integration, frontend (with `make test-serving` on its image), extraction service (`make test-extraction`, in its own image). Skipped with `[skip tests]` in commit message or `skip_tests` workflow dispatch input
3. **Build images** — only changed components, pushed to ghcr.io. Build jobs gate on tests passing (or being skipped)

~10 min total. Workers build as a matrix (kokoro-cpu, kokoro-gpu, yolo-cpu, yolo-gpu) — if one fails, all cancel.

**Deploy is manual** — `make prod-env && make deploy` from a Tailscale-connected machine. See `scripts/deploy.sh`. CI does not deploy.

## Integration Tests in CI

`make dev-ci` builds and starts the full stack with `--wait` (blocks until all healthchecks pass or timeout at 300s).

**Volume permissions:** Dev overlay uses Docker named volumes (`gateway-data`, `images`) for the gateway. Named volumes get correct ownership from the Dockerfile's `chown` on first mount — no host-side prep needed.

**Log collection:** The "Show logs on failure" step must use the same compose flags as startup (`-p yapit-dev --env-file .env --env-file .env.dev -f docker-compose.yml -f docker-compose.dev.yml`). Without matching project name, compose finds no containers.

**Env files:** CI creates a minimal `.env` (API keys, replica counts). `.env.dev` is committed and provides the rest.

## Debugging CI Failures

Find the breaking commit first (`gh run list`). Don't trust error messages at face value — they may be downstream symptoms (e.g., "gateway unhealthy" when the real issue is a dependency like postgres crashing).

Check `gh run view <id> --log-failed` for the failing job's output. If log collection shows nothing, the project name mismatch above is likely the cause.

## Workflow Dispatch

Manual triggers via `workflow_dispatch`:
- `skip_tests` — bypass test jobs
- `force_build_all` — build all images regardless of path changes
- `force_build` — comma-separated list of specific services to rebuild (e.g. `gateway,defuddle`)

Example: `gh workflow run deploy.yml -f force_build=gateway`

**Gotcha:** `dorny/paths-filter` marks all files as changed on `workflow_dispatch` (no base commit to diff against). Build conditions use `github.event_name != 'workflow_dispatch'` to ignore `changes` outputs on manual dispatch — only `force_build`/`force_build_all` control what builds.

## Adding New Images

New Docker images default to private on ghcr.io. After first CI build, set package visibility to public in GitHub package settings.
