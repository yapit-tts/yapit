SHELL := bash

-include .env

DEV_COMPOSE = docker compose -p yapit-dev --profile metrics --env-file .env --env-file .env.dev -f docker-compose.yml -f docker-compose.dev.yml
SELFHOST_COMPOSE = docker compose --env-file .env.selfhost -f docker-compose.yml -f docker-compose.selfhost.yml

# Takes a fresh checkout or worktree to a working environment. Every worktree of a repo shares one
# hooks directory, and the hook `pre-commit install` writes runs the venv of the worktree that
# installed it; this one runs whichever worktree is committing, in its own environment.
install:
	uv sync --all-extras
	npm ci --prefix frontend --onnxruntime-node-install-cuda=skip
	@hooks=$$(git rev-parse --path-format=absolute --git-common-dir)/hooks; \
	mkdir -p "$$hooks" && \
	printf '%s\n' '#!/usr/bin/env bash' 'exec uv run --frozen --all-extras pre-commit run --hook-stage pre-commit' > "$$hooks/pre-commit" && \
	chmod +x "$$hooks/pre-commit" && \
	echo "Installed the pre-commit hook in $$hooks"

define create-dev-user
	@echo "Creating dev user dev@example.com (prints an API token for it)..."
	uv run python scripts/create_user.py
endef

check-dev-env:
	@if grep -q "^ENV_MARKER=prod" .env 2>/dev/null; then \
		echo "Error: .env has prod secrets! Run 'make dev-env' first."; exit 1; \
	fi

dev-cpu: check-dev-env down
	$(DEV_COMPOSE) --profile stripe up -d --build
	$(call create-dev-user)

dev-ci: down
	$(DEV_COMPOSE) up -d --build --wait --wait-timeout 300

down:
	$(DEV_COMPOSE) --profile stripe down -v --remove-orphans

# Settings has no defaults, so a key added to the example since .env.selfhost was copied would
# stop the gateway at startup. Missing keys are appended with the example's value. A key with no
# safe value has SET_ME as its value in the example; any SET_ME left in .env.selfhost, fresh copy
# or appended, stops here and is named, before anything starts.
sync-selfhost-env:
	@test -f .env.selfhost || { echo "Error: no .env.selfhost. Run 'cp .env.selfhost.example .env.selfhost' first."; exit 1; }
	@missing=$$(comm -23 <(grep -oE '^[A-Z][A-Z0-9_]*=' .env.selfhost.example | tr -d = | sort -u) \
	                     <(grep -oE '^[A-Z][A-Z0-9_]*=' .env.selfhost | tr -d = | sort -u)); \
	if [ -n "$$missing" ]; then \
		{ echo; echo "# Added by make self-host on $$(date +%F), with the values from .env.selfhost.example"; \
		  for key in $$missing; do grep -m1 "^$$key=" .env.selfhost.example; done; } >> .env.selfhost; \
		echo "Added to .env.selfhost with the example's values (CHANGELOG.md says what each one is for):"; \
		echo "$$missing" | sed 's/^/  /'; \
	fi
	@unset_keys=$$(grep -oE '^[A-Z][A-Z0-9_]*=SET_ME' .env.selfhost | cut -d= -f1); \
	if [ -n "$$unset_keys" ]; then \
		echo "Error: .env.selfhost has keys still set to SET_ME; give them values (comments in .env.selfhost.example say what):"; \
		echo "$$unset_keys" | sed 's/^/  /'; \
		exit 1; \
	fi

self-host: sync-selfhost-env
	$(SELFHOST_COMPOSE) up -d --build

# Boot from scratch and verify: healthchecks, a gateway restart (seeding must be
# idempotent against the already-seeded DB), then the smoke checks.
self-host-ci: sync-selfhost-env
	$(SELFHOST_COMPOSE) up -d --build --wait --wait-timeout 900
	$(SELFHOST_COMPOSE) restart gateway
	timeout 120 bash -c 'until curl -fsS http://localhost:8000/health; do sleep 2; done'
	$(MAKE) self-host-smoke

self-host-smoke:
	SELFHOST_COMPOSE="$(SELFHOST_COMPOSE)" scripts/selfhost-smoke.sh

self-host-logs:
	$(SELFHOST_COMPOSE) ps -a
	$(SELFHOST_COMPOSE) logs

self-host-down:
	$(SELFHOST_COMPOSE) --profile metrics down

dev-user:
	$(call create-dev-user)

# A new API token for dev@example.com, alone on stdout: curl -H "Authorization: Bearer $$(make -s dev-token)" ...
dev-token:
	@uv run python scripts/create_user.py 2>/dev/null

test: test-unit test-frontend test-serving test-extraction test-integration

test-local: test-unit test-frontend test-serving test-extraction test-integration-local

test-unit:
	uv run pytest tests --ignore=tests/integration --ignore=tests/serving -v -m "not gemini and not live"

# Line and branch coverage of yapit in the unit tests, which fails under 100%.
# TESTS="tests/a.py tests/b.py" runs those files alone, without the threshold.
# Each of the JOBS processes starts its own Postgres and Redis containers.
JOBS ?= 5
coverage:
	@$(if $(TESTS),,command -v pandoc >/dev/null || { \
		echo "Error: pandoc is not on PATH. The EPUB tests skip without it, so coverage cannot reach 100%."; \
		echo "yapit/gateway/Dockerfile has the version the gateway runs."; exit 1; })
	uv run pytest $(or $(TESTS),tests) --ignore=tests/integration --ignore=tests/serving -q -m "not gemini and not live" \
		-n $(JOBS) --dist worksteal --cov --cov-report=term $(if $(TESTS),--cov-fail-under=0)

test-frontend:
	npm test --prefix frontend

# What the frontend image's nginx answers to each kind of reader, for the hosted image and for the selfhost one.
test-serving:
	image=$$(docker build -q frontend) && \
	selfhost=$$(docker build -q --build-arg VITE_ENV_FILE=.env.selfhost frontend) && \
	FRONTEND_IMAGE=$$image SELFHOST_FRONTEND_IMAGE=$$selfhost uv run pytest tests/serving -v

# The extraction service's tests run in its own image, against the Chromium it ships, with no network:
# the web they fetch is a stub inside the test process.
test-extraction:
	docker build -f docker/defuddle/Dockerfile --target test -t yapit-defuddle-test .
	docker run --rm --network none yapit-defuddle-test

# The gateway's request signatures against Cloudflare Research's live verifier; needs the internet, so not part of `make test`.
test-signing-live:
	uv run pytest tests -v -m live

test-integration:
	uv run pytest tests/integration -v

test-integration-local:
	uv run pytest tests/integration -v -m "not gemini"

test-gemini:
	uv run pytest tests -v -m "gemini"

# Database migrations (for prod schema changes)
# Resets DB to migration state, generates migration, auto-fixes known issues, and tests it
# Usage: make migration-new MSG="add user preferences"
# The final check runs the migrations on a fresh yapit_test database
migration-new:
ifndef MSG
	$(error MSG is required. Usage: make migration-new MSG="description")
endif
	@$(DEV_COMPOSE) ps postgres --format '{{.Status}}' | grep -q "Up" || (echo "Starting postgres..." && $(DEV_COMPOSE) up -d postgres --wait)
	@echo "Resetting database to migration state..."
	@$(DEV_COMPOSE) exec -T postgres psql -U yapit -d yapit -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" > /dev/null
	@cd yapit/gateway && DATABASE_URL="postgresql+psycopg://yapit:yapit@localhost:5432/yapit" uv run alembic upgrade head
	@echo "Generating migration..."
	@cd yapit/gateway && DATABASE_URL="postgresql+psycopg://yapit:yapit@localhost:5432/yapit" uv run alembic revision --autogenerate -m "$(MSG)"
	@echo "Auto-fixing sqlmodel types..."
	@find yapit/gateway/migrations/versions -name "*.py" -exec sed -i 's/sqlmodel\.sql\.sqltypes\.AutoString()/sa.String()/g' {} \;
	@echo "Testing migration on fresh DB (yapit_test)..."
	@$(DEV_COMPOSE) exec -T postgres psql -U yapit -d postgres -c "DROP DATABASE IF EXISTS yapit_test;" -c "CREATE DATABASE yapit_test;" > /dev/null
	@cd yapit/gateway && DATABASE_URL="postgresql+psycopg://yapit:yapit@localhost:5432/yapit_test" uv run alembic upgrade head
	@echo "✓ Migration generated and verified"
	@echo "Review: yapit/gateway/migrations/versions/"
	@echo "Restart dev: make dev-cpu"

# Decrypt .env.sops for dev
# Convention: DEV_* → dev only, PROD_* → prod only, _* → never, no prefix → shared
dev-env:
	@if [ -z "$$YAPIT_SOPS_AGE_KEY_FILE" ]; then \
		echo "Error: Set YAPIT_SOPS_AGE_KEY_FILE to the yapit age key path"; exit 1; \
	fi
	@SOPS_AGE_KEY_FILE=$$YAPIT_SOPS_AGE_KEY_FILE sops -d .env.sops \
		| grep -v "^#" \
		| grep -v "^_" \
		| grep -v "^PROD_" \
		| sed 's/^DEV_//' \
		> .env
	@echo "ENV_MARKER=dev" >> .env
	@echo "Created .env for dev"

# Decrypt .env.sops for prod operations (e.g., stripe_setup.py --prod)
# WARNING: Run `make dev-env` after you're done with prod operations!
prod-env:
	@if [ -z "$$YAPIT_SOPS_AGE_KEY_FILE" ]; then \
		echo "Error: Set YAPIT_SOPS_AGE_KEY_FILE to the yapit age key path"; exit 1; \
	fi
	@SOPS_AGE_KEY_FILE=$$YAPIT_SOPS_AGE_KEY_FILE sops -d .env.sops \
		| grep -v "^#" \
		| grep -v "^_" \
		| grep -v "^DEV_" \
		| sed 's/^PROD_//' \
		> .env
	@echo "ENV_MARKER=prod" >> .env
	@echo "⚠️  Created .env with PROD keys - run 'make dev-env' when done!"
	@echo "You can now run: uv run --env-file=.env python scripts/stripe_setup.py --prod"

format:
	uv run ruff check --fix .
	uv run ruff format .

check: check-backend check-frontend

check-backend:
	uvx ty@0.0.56 check yapit/  # keep in sync with .pre-commit-config.yaml ty-check hook

check-frontend:
	# tsconfig.json is a solution file (files: []), so plain `tsc --noEmit` checks nothing —
	# -b follows the project references, same as the build does.
	cd frontend && npm run lint && npx tsc -b --force

# Releases
define do_release
	@LAST=$$(git describe --tags --abbrev=0 2>/dev/null || echo "v0.0.0"); \
	IFS='.' read -r MAJOR MINOR PATCH <<< "$${LAST#v}"; \
	case "$(1)" in \
		patch) PATCH=$$((PATCH + 1));; \
		minor) MINOR=$$((MINOR + 1)); PATCH=0;; \
		major) MAJOR=$$((MAJOR + 1)); MINOR=0; PATCH=0;; \
	esac; \
	NEW="v$$MAJOR.$$MINOR.$$PATCH"; \
	echo "$$LAST → $$NEW"; \
	sed -i "s/^## Unreleased/## $$NEW — $$(date +%Y-%m-%d)/" CHANGELOG.md; \
	git add CHANGELOG.md; \
	git commit -m "Release $$NEW"; \
	git tag -m "$$NEW" "$$NEW"; \
	echo "Tagged $$NEW. Run 'make gh-release' to push and publish."
endef

release-patch:
	$(call do_release,patch)

release-minor:
	$(call do_release,minor)

release-major:
	$(call do_release,major)

gh-release:
	@git push && git push --tags
	@TAG=$$(git describe --tags --abbrev=0); \
	BODY=$$(sed -n "/^## $$TAG/,/^## v/{/^## v/!p;}" CHANGELOG.md | sed '1d'); \
	gh release create "$$TAG" --title "$$TAG" --notes "$$BODY"

# Prod operations
deploy:
	./scripts/deploy.sh

PROD_GATEWAY = $$(docker ps -qf name=yapit_gateway)

warm-cache:
	@echo "Starting warm-cache in tmux session on prod..."
	@ssh $(VPS_HOST) 'tmux kill-session -t warm-cache 2>/dev/null; tmux new-session -d -s warm-cache "docker exec $(PROD_GATEWAY) python -m yapit.gateway.warm_cache 2>&1 | tee /tmp/warm-cache.log; echo DONE; sleep 86400"'
	@echo "Attaching to tmux session..."
	@ssh -t $(VPS_HOST) 'tmux attach -t warm-cache'

# Metrics

# Sign-ups, sign-in methods and returns, read-only from prod Postgres.
# make user-stats (overview, or ARGS="users --sort plan"); make users ARGS="--since 2026-09-01"; make retention; ARGS="--help"
user-stats:
	@VPS_HOST="$(VPS_HOST)" uv run scripts/user_stats.py $(or $(ARGS),overview)

users:
	@VPS_HOST="$(VPS_HOST)" uv run scripts/user_stats.py users --sort last-sign-in $(ARGS)

retention:
	@VPS_HOST="$(VPS_HOST)" uv run scripts/user_stats.py retention $(ARGS)

# Sync metrics from prod TimescaleDB to local DuckDB
sync-metrics:
	@mkdir -p data
	@echo "Exporting metrics from prod..."
	@ssh $(VPS_HOST) 'docker exec $$(docker ps -qf name=metrics-db) \
		psql -U metrics -d metrics -c "COPY (SELECT * FROM metrics_event ORDER BY timestamp) TO STDOUT WITH CSV HEADER"' \
		> data/metrics_raw.csv
	@echo "Exporting hourly aggregates..."
	@ssh $(VPS_HOST) 'docker exec $$(docker ps -qf name=metrics-db) \
		psql -U metrics -d metrics -c "COPY (SELECT * FROM metrics_hourly ORDER BY bucket DESC) TO STDOUT WITH CSV HEADER"' \
		> data/metrics_hourly.csv
	@echo "Exporting daily aggregates..."
	@ssh $(VPS_HOST) 'docker exec $$(docker ps -qf name=metrics-db) \
		psql -U metrics -d metrics -c "COPY (SELECT * FROM metrics_daily ORDER BY bucket DESC) TO STDOUT WITH CSV HEADER"' \
		> data/metrics_daily.csv
	@echo "Exporting TimescaleDB job stats and errors..."
	@ssh $(VPS_HOST) 'docker exec $$(docker ps -qf name=metrics-db) \
		psql -U metrics -d metrics -c "COPY (SELECT j.job_id, j.application_name, j.proc_name, j.hypertable_name, j.schedule_interval, j.scheduled, s.job_status, s.last_run_status, s.last_run_started_at, s.last_successful_finish, s.last_run_duration, s.next_start, s.total_runs, s.total_successes, s.total_failures FROM timescaledb_information.jobs j LEFT JOIN timescaledb_information.job_stats s USING (job_id) ORDER BY j.job_id) TO STDOUT WITH CSV HEADER"' \
		> data/timescale_jobs.csv
	@ssh $(VPS_HOST) 'docker exec $$(docker ps -qf name=metrics-db) \
		psql -U metrics -d metrics -c "COPY (SELECT job_id, proc_name, start_time, finish_time, sqlerrcode, err_message FROM timescaledb_information.job_errors ORDER BY finish_time DESC LIMIT 500) TO STDOUT WITH CSV HEADER"' \
		> data/timescale_job_errors.csv
	@echo "Converting to DuckDB..."
	@uv run --with duckdb python scripts/csv_to_duckdb.py
	@rm -f data/metrics_raw.csv data/metrics_hourly.csv data/metrics_daily.csv
	@echo "✓ Metrics synced to data/metrics.duckdb"

# Sync logs from prod (from Docker volume)
sync-logs:
	@echo "Syncing logs from prod..."
	@mkdir -p data/logs
	@rsync -avz --progress $(VPS_HOST):/var/lib/docker/volumes/yapit_gateway-data/_data/logs/*.jsonl* data/logs/
	@echo "Decompressing logs..."
	@gunzip -f data/logs/*.jsonl.gz 2>/dev/null || true
	@echo "✓ Logs synced to data/logs/"

# Sync all data (metrics + logs)
sync-data: sync-metrics sync-logs

# Run health analysis (syncs data, runs Claude, sends to Discord)
report:
	@./scripts/report.sh

report-post-deploy:
	@./scripts/report.sh --after-deploy

# Run local dashboard (syncs first)
dashboard: sync-metrics
	@echo "Starting dashboard..."
	@(sleep 2 && xdg-open http://localhost:8502 2>/dev/null || open http://localhost:8502 2>/dev/null || true) &
	@PYTHONPATH=. uv run --with streamlit,pandas,plotly,duckdb,numpy streamlit run dashboard/__init__.py --server.port 8502 --server.headless true

# Dashboard without sync (use existing local data)
dashboard-local:
	@echo "Starting dashboard with local data..."
	@(sleep 2 && xdg-open http://localhost:8502 2>/dev/null || open http://localhost:8502 2>/dev/null || true) &
	@PYTHONPATH=. uv run --with streamlit,pandas,plotly,duckdb,numpy streamlit run dashboard/__init__.py --server.port 8502 --server.headless true

