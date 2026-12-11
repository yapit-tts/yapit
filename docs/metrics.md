# Metrics

Separate TimescaleDB instance for metrics (isolated from main Postgres).

## Architecture

- **Write path**: Gateway → asyncpg → TimescaleDB (batched every 5s)
- **Read path**: `make sync-metrics` exports to local DuckDB → `make dashboard`
- **Schema**: `docker/metrics-init.sql`
- **Code**: `yapit/gateway/metrics.py`

### Writer self-healing (2026-08)

The writer survives an unreachable metrics DB (startup or mid-life): events buffer in a bounded deque (10k, oldest dropped first) and every tick retries connect/write with backoff (5s→60s). ERROR logged on outage start + every 10 min while down; on recovery an INFO log plus a `warning` metrics event (`Metrics DB outage recovered`, with outage duration and drop count) land in the DB itself.

Why this exists: Swarm deploys race the gateway (`update_config: start-first`) against metrics-db (`stop-first`, required — single Postgres volume). A gateway task can come up seconds before the metrics-db task's DNS name resolves. The pre-2026-08 writer gave up permanently on that first failure — a 5-day silent metrics blackout (2026-08-07 → 08-12). Swarm has no `depends_on`, so the race itself stays; the self-healing client is the fix. Liveness: the writer writes a `heartbeat` event whenever `HEARTBEAT_INTERVAL_S` passes without any other write, so a live pipeline never leaves a longer gap in `metrics_event`; `scripts/metrics_freshness.py` (run by `report.sh`) imports that constant and turns a longer gap into a deterministic STALE verdict.

## Event Types

### TTS
- `synthesis_queued` — Job pushed to queue (queue_depth, queue_type)
- `synthesis_complete` — Worker finished (queue_wait_ms, worker_id, queue_type)
- `synthesis_error` — Synthesis failed
- `synthesis_evicted` — A queued job taken off the queue on purpose before a worker pulled it, so it has no `synthesis_complete` (user_id, document_id, block_idx, variant_hash, `data.job_id`, `data.reason`)
  - `data.reason` `cursor_moved`: playback jumped away from the blocks it had asked for
  - `data.reason` `audio_job_cancelled`: the audio job awaiting it was cancelled or replaced

### Reliability
- `job_requeued` — Visibility timeout fired, job re-queued (`worker_id` that held it, retry_count, `data.stuck_seconds`)
- `job_dlq` — Job exceeded max retries, moved to dead letter queue (`worker_id` that held it last)

### Liveness
- `gateway_started` — Once per gateway process, at startup, to match a restart to a line in the VPS deploy log (`data.commit`, `data.container`)
  - `data.commit`: the `GIT_COMMIT` the image was built from, `unknown` for a local build. CI tags each gateway image `ghcr.io/yapit-tts/gateway:<commit>`, so it names the image too.
  - `data.container`: the hostname, which in Docker is the container id
- `heartbeat` — Written by the metrics writer after `HEARTBEAT_INTERVAL_S` without any other write (and on its first idle tick). No other fields; the freshness check's only input.

### Detection (YOLO)
- `detection_queued` — Detection job pushed (queue_depth)
- `detection_complete` / `detection_error` — Worker results (worker_id, `worker_latency_ms` its processing time, `queue_wait_ms` from push or requeue to the worker taking it)

### Document Extraction
- `document_extraction_complete` — Emitted for every document extraction (all paths). `processor_slug` identifies the method: `pymupdf`, `epub`, `passthrough`, `defuddle:static`, `defuddle:static-bot`, `defuddle:playwright`, `defuddle:playwright-styled`, `gemini`. Has `duration_ms` (top-level column), `data.chars`, `data.images`, `data.pages`.
- `document_extraction_error` — Extraction failed. `processor_slug`, `data.error`, `data.content_type`.
- `extraction_estimate` — Pre-check token estimate before processing (estimated_tokens, num_pages, tolerance)
- `page_extraction_complete` — Per-page Gemini extraction (all token counts + `cached_content_token_count` for prompt cache utilization)
- `page_extraction_error` — Gemini page extraction failed (status codes)
- `figure_count_mismatch` — YOLO detected N figures but Gemini output M placeholders (page_idx, yolo_count, gemini_count, delta, content_hash)

### Cache
- `document_cache_hit` — URL/upload cache hit
- `extraction_cache_hit` — One per requested page found in the AI extraction cache (`page_idx`); logged once per request, by the handler's lookup
- `cache_hit` — Variant already synthesized (audio cache)

### Saved audio files
The files a user saves from a document's audio (`yapit/gateway/audio_export.py`), kept 24 hours within `AUDIO_EXPORT_MAX_SIZE_MB`.
- `audio_export_built` — A file finished building (`user_id` who started it, `data.format`, `data.seconds`, `data.bytes`)
- `audio_export_deleted_early` — The size bound deleted a file before its 24 hours were over (`data.bytes`; `user_id` whose build needed the room, none when the room was for a file another gateway wrote). Files whose day is over are deleted without an event.
- `audio_export_refused` — A build could not hold the room for its file and failed (`user_id` who started it, `data.reason`: `larger_than_bound`, the file alone is over the bound, or `no_room`, the files being downloaded and the other builds leave none; `data.bytes` the room asked for; `data.while_building` false when refused before its first block, true when it failed partway)
- `audio_export_download_cut_off` — A download of a file was ended at its deadline, which lets its file go for deletion; the client gets it short of its length (`data.bytes`, the file's)

### URL Fetching
- `url_fetch` — HTTP download (duration_ms, content_type, size_bytes, errors)
- `markxiv_error` — arXiv extraction failures

### WebSocket
- `ws_connect` / `ws_disconnect` — Connection lifecycle

### Batch
- `batch_job_submitted` / `batch_job_complete` / `batch_job_failed` — Gemini batch extraction lifecycle

### Billing
- `stripe_webhook` — A Stripe webhook the gateway handled (duration_ms, `status_code` it answered: 200, or 500 when the handler failed, with `data.error`; `data.event_type`). Event types it ignores leave none.
- `billing_sync_drift` — Background sync detected drift from Stripe
- `billing_processed` — TTS billing consumer batch (duration_ms, text_length, data.events_count, data.users_count). Reconcile count(synthesis_complete) vs sum(data.events_count) to detect lost billing events.

### Rate Limiting
- `api_rate_limit` — External API returned 429 (status_code, retry_count, data.api_name). Emitted before retry from API adapters.

## Retention & Aggregates

| Data | Retention |
|------|-----------|
| Raw events (`metrics_event`) | 30 days |
| Hourly aggregates (`metrics_hourly`) | 1 year |
| Daily aggregates (`metrics_daily`) | Forever |

Compression kicks in at 7 days (segmented by event_type, model_slug).

## Schema Migrations

init.sql only runs on first container start. For existing databases:

1. Write migration in `docker/metrics-migrations/NNN_description.sql`
2. Apply manually — **the `-i` flag on `docker exec` is required** for stdin piping:
   ```
   cat docker/metrics-migrations/NNN.sql | ssh yapit-prod 'docker exec -i $(docker ps -qf name=metrics-db) psql -U metrics -d metrics'
   ```
   Without `-i`, docker exec doesn't attach stdin — psql sees EOF and exits silently with no error, no SQL executed.
3. Update init.sql to reflect current full schema (for fresh deploys)

During development: just nuke the volume (`docker volume rm yapit_metricsdata`) and redeploy.

## Dashboard

`dashboard/` module with modular structure:

- `tabs/` — Overview, TTS, Documents (unified: detection + extraction + batch), Reliability, Usage
- `theme.py` — Dark mode (GitHub-style colors)
- `data.py` — DuckDB queries
- `components.py` — Reusable chart components

```bash
make dashboard        # syncs from prod, then runs local dashboard
make dashboard-local  # runs dashboard on existing local data
make sync-metrics     # just sync, no dashboard
```

**Features:**
- Executive summary with KPIs and sparklines, always-visible Trends section using daily aggregates
- Per-worker and per-model breakdowns
- Gemini token cost calculation ($0.50/M input, $3.00/M output)
- Cache stats integrated into relevant sections
- Usage heatmap (hour × day) and user distribution
- User Type filter (All/Guest/Registered) — segments raw metrics events by `anon-` prefix
- Date range: quick toggles (7d/14d/30d) replace calendar picker

## Sign-ups and returns

Who signs up, how (Google, GitHub, email) and whether they come back comes from the main Postgres, not the metrics DB, through `scripts/user_stats.py`: `make user-stats` for the overview, `make users` for the per-user table and `make retention` for monthly cohorts. It reads prod read-only over ssh. `make user-stats ARGS=--help` says what counts as active.

## Health Reports

Automated analysis via `make report`:

1. Syncs metrics (DuckDB), the TimescaleDB job stats and errors (`data/timescale_*.csv`), and logs from prod
2. Runs the deterministic checks and puts them first in the agent's input: metrics freshness (`scripts/metrics_freshness.py`, a STALE verdict the agent leads with), TimescaleDB job health (`scripts/timescale_jobs.py`, a FAILING job is an issue), and log coverage (`scripts/gateway_log.py span`, LOG LOSS when the synced logs begin after the window start)
3. Runs Claude with read-only tools to analyze system health, in a clone of the checkout holding the synced data and no `.env`
4. Saves the full report to `~/logs/yapit-reports/` and records the run in `~/logs/runs/yapit-health-report.jsonl`
5. Notifies (email, via the dotfiles `alert-send`) only when the report opened with ⚠️ issues, or when its status line could not be read at all — a green day and an anomaly note are read from the laptop's yapit dashboard instead. `scripts/report.sh --classify < report.md` prints the verdict that decides this.

The weekly report is too slow for an outage only the operator can end. For those the gateway emails `OPS_ALERT_EMAIL` itself, through the same SMTP settings as sign-in emails, at most once an hour per outage (`yapit/gateway/ops_alert.py`). Today that is one outage: the AI Transform provider answering HTTP 402, out of credit.

```bash
make sync-logs        # rsync + decompress logs from prod
make sync-data        # sync metrics + logs
make report           # full analysis
make report-post-deploy  # with deploy context
```

**Note:** The visibility timeout values in the report prompt are a copy of the constants in `yapit/gateway/__init__.py` — when changing them, update `scripts/report.sh` in the same commit. So are the saved audio files' bound (`AUDIO_EXPORT_MAX_SIZE_MB` in `.env.prod`) and download deadline (`DOWNLOAD_GRACE_S`, `DOWNLOAD_MIN_BYTES_PER_S` in `yapit/gateway/api/v1/audio_jobs.py`), against which the report judges their churn.

## Gotchas

- **Token counts are Gemini-specific** — `prompt_tokens`, `candidates_tokens`, `thoughts_tokens`, `cached_content_token_count`, `total_tokens` columns only populated for Gemini extractions.
- **Schema design: columns vs JSONB `data`** — Dedicated columns for fields that need aggregation (token counts, latencies, queue depths — used in continuous aggregates and dashboard queries). JSONB `data` field for ad-hoc context (error messages, content hashes, job IDs). When adding a new field, ask: "will this be aggregated/trended?" → column. "Just extra context for debugging?" → `data`.
