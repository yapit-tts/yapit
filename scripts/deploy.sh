#!/usr/bin/env bash
# Deploy to production via Docker Stack
#
# Prerequisites: run `make prod-env` to create .env with prod secrets.
#
# Steps:
#   1. Load .env (prod secrets from sops)
#   2. Sync files to VPS
#   3. Deploy stack
#   4. Wait for Docker Swarm rolling update to complete
#   5. Verify endpoints and check for rollbacks
#   6. Update the external workers
#   7. Remove images no running container uses
#   8. On any exit: append one entry to the deploy log on the VPS and send a
#      deploy notification (email, via dotfiles bin/alert-send) — failure and
#      success both: deploys are rare and run by hand, so the completion mail
#      is wanted, unlike the failure-only unattended alerts
#
# Config via .env (from sops):
#   VPS_HOST          - SSH host (e.g. yapit-prod)
#
# Environment variables:
#   SKIP_VERIFY       - Set to 1 to skip post-deploy verification
#   TIMEOUT           - Max seconds to wait for update (default: 120)
set -euo pipefail

cd "$(dirname "$0")/.."

log() { echo "==> $*"; }

notify() {
  local icon="$1" body="$2"
  command -v alert-send >/dev/null 2>&1 \
    || { echo "alert-send not on PATH — no deploy notification" >&2; return; }
  printf '%s' "$body" | alert-send "${icon} yapit deploy: ${GIT_COMMIT:0:12}" \
    || echo "deploy notification failed (continuing)" >&2
}

die() {
  REASON="$*"
  echo "ERROR: $*" >&2
  exit 1
}

# The deploy log's entry for this run: the commit deployed (-dirty when the
# checkout differs from it, since the stack file is synced from the checkout),
# the commit the running gateway image reports, the outcome, the subject, and
# what went wrong, if anything.
record() {
  local rc=$? outcome icon
  if [ "$VERIFIED" = 1 ] && [ "$WORKERS_UPDATED" = 1 ]; then outcome=shipped icon="✅"
  elif [ "$VERIFIED" = 1 ]; then outcome=shipped-workers-behind icon="⚠️"
  elif [ "$SHIPPED" = 1 ]; then outcome=shipped-unverified icon="⚠️"
  else outcome=not-shipped icon="❌"
  fi
  [ "$rc" = 0 ] || [ -n "$REASON" ] || REASON="deploy.sh exited $rc"

  local deployed="${GIT_COMMIT:0:12}"
  git diff --quiet "$GIT_COMMIT" 2>/dev/null || deployed="$deployed-dirty"
  local gateway subject entry
  gateway=$(curl -sf --max-time 10 "$PROD_URL/api/version" | grep -oP '"commit":\s*"\K[^"]{0,12}' || echo unknown)
  subject=$(git log -1 --format=%s "$GIT_COMMIT" 2>/dev/null || echo "")
  entry="$(date -u +%Y-%m-%dT%H:%M:%SZ)  deployed=$deployed  gateway=$gateway  $outcome  $subject${REASON:+  | $REASON}"

  echo "==> $entry"
  if [ -z "${VPS_HOST:-}" ]; then
    echo "VPS_HOST unknown — this run is not in the deploy log" >&2
  elif ! printf '%s\n' "$entry" | ssh -o ConnectTimeout=10 "$VPS_HOST" "cat >> $DEPLOY_LOG"; then
    echo "Could not append to $VPS_HOST:$DEPLOY_LOG — append the line above by hand" >&2
  fi
  notify "$icon" "$outcome: $subject${REASON:+
$REASON}"
}

GIT_COMMIT="${GIT_COMMIT:-$(git rev-parse HEAD)}"
DEPLOY_LOG="/opt/yapit/deploys.log"
DEPLOY_DIR="/opt/yapit/deploy"
STACK_NAME="yapit"
PROD_URL="https://yapit.md"
TIMEOUT="${TIMEOUT:-120}"

SHIPPED=0   # docker stack deploy was reached
VERIFIED=0  # and every check after it passed
WORKERS_UPDATED=0  # and every host in WORKER_HOSTS was updated
REASON=""
trap record EXIT

# --- Load .env ---
[ -f .env ] || die ".env not found — run 'make prod-env' first"
set -a; source .env; set +a
[[ "${ENV_MARKER:-}" == "prod" ]] || die ".env is not prod — run 'make prod-env' first"

# --- Sync files to VPS ---
log "Syncing files to VPS..."
scp docker-compose.prod.yml "$VPS_HOST:$DEPLOY_DIR/"
scp .env "$VPS_HOST:$DEPLOY_DIR/.env"
scp .env.prod "$VPS_HOST:$DEPLOY_DIR/"
ssh "$VPS_HOST" "mkdir -p $DEPLOY_DIR/docker"
scp docker/metrics-init.sql "$VPS_HOST:$DEPLOY_DIR/docker/"
scp scripts/sync-cf-firewall.sh "$VPS_HOST:/opt/yapit/sync-cf-firewall.sh"

# Snapshot gateway UpdateStatus before deploy so we can detect new updates vs stale state.
# UpdateStatus.CompletedAt persists from previous deploys — comparing lets us distinguish
# "completed from last time" vs "completed just now" vs "never updated" (null).
# A missing service (fresh server, first deploy) yields "null" — only SSH failure is fatal.
GW_PRE_DEPLOY=$(ssh "$VPS_HOST" "docker service inspect ${STACK_NAME}_gateway --format '{{json .UpdateStatus}}' 2>/dev/null || echo null") || die "Failed to snapshot gateway state (SSH error)"

# --- Deploy stack ---
# --prune removes the stack's services that docker-compose.prod.yml no longer defines;
# without it they keep running.
log "Deploying stack for commit: ${GIT_COMMIT:0:12}"
SHIPPED=1
ssh "$VPS_HOST" "cd $DEPLOY_DIR && set -a && source .env && source .env.prod && set +a && GIT_COMMIT=${GIT_COMMIT} docker stack deploy -c docker-compose.prod.yml $STACK_NAME --with-registry-auth --prune" \
  || die "docker stack deploy failed"

# --- Verify ---
if [ "${SKIP_VERIFY:-0}" = "1" ]; then
  log "Skipping verification"
  REASON="verification skipped (SKIP_VERIFY=1)"
  exit 0
fi

log "Waiting for gateway convergence (timeout: ${TIMEOUT}s)..."
UPDATE_ELAPSED=0
while [ "$UPDATE_ELAPSED" -lt "$TIMEOUT" ]; do
  GW_STATE=$(ssh "$VPS_HOST" "docker service inspect ${STACK_NAME}_gateway --format '{{json .UpdateStatus}}'") || die "Failed to check gateway state (SSH/inspect error)"

  # No update status = service was never updated or no update needed
  if [ "$GW_STATE" = "null" ] || [ -z "$GW_STATE" ]; then
    echo "  ✓ Gateway not updated (no config change)"
    break
  fi

  GW_UPDATE_STATE=$(echo "$GW_STATE" | grep -oP '"State":\s*"\K[^"]+' || echo "")

  case "$GW_UPDATE_STATE" in
    completed)
      # If state is same as before deploy, no new update happened
      if [ "$GW_STATE" = "$GW_PRE_DEPLOY" ]; then
        echo "  ✓ Gateway not updated (no config change)"
      else
        echo "  ✓ Gateway update completed after ${UPDATE_ELAPSED}s"
      fi
      break
      ;;
    rollback_completed)
      if [ "$GW_STATE" != "$GW_PRE_DEPLOY" ]; then
        echo "  ✗ Gateway rolled back after ${UPDATE_ELAPSED}s"
        die "Gateway rolled back! Check: docker service ps ${STACK_NAME}_gateway --no-trunc"
      fi
      echo "  ✓ Gateway not updated (no config change)"
      break
      ;;
    paused|rollback_paused)
      die "Gateway update ${GW_UPDATE_STATE}! Manual intervention needed: docker service update ${STACK_NAME}_gateway"
      ;;
    *)
      sleep 5
      UPDATE_ELAPSED=$((UPDATE_ELAPSED + 5))
      echo "  ... gateway update in progress (${UPDATE_ELAPSED}s, state: ${GW_UPDATE_STATE:-unknown})"
      ;;
  esac
done

if [ "$UPDATE_ELAPSED" -ge "$TIMEOUT" ]; then
  die "Gateway update timed out after ${TIMEOUT}s. State: $(echo "$GW_STATE" | grep -oP '"State":\s*"\K[^"]+' || echo unknown)"
fi

log "Checking other services..."
ROLLED_BACK=""
for svc in $(ssh "$VPS_HOST" "docker stack services $STACK_NAME --format '{{.Name}}'" 2>/dev/null); do
  [ "$svc" = "${STACK_NAME}_gateway" ] && continue
  STATUS=$(ssh "$VPS_HOST" "docker service inspect $svc --format '{{.UpdateStatus.State}}'" 2>/dev/null || echo "")
  if [ "$STATUS" = "rollback_completed" ]; then
    echo "  ✗ $svc: ROLLED BACK"
    ROLLED_BACK="$ROLLED_BACK $svc"
  fi
done

if [ -n "$ROLLED_BACK" ]; then
  die "Services rolled back:$ROLLED_BACK. Check: docker service ps <service> --no-trunc"
fi
echo "  ✓ All services OK"

log "Verifying endpoints..."
HEALTH_OK=0
for i in 1 2 3 4 5; do
  if curl -sf "https://yapit.md/api/health" > /dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  echo "  ... API not ready (attempt $i/5)"
  sleep 3
done
[ "$HEALTH_OK" = "1" ] || die "API health check failed after 5 attempts"
echo "  ✓ API healthy"

if ! curl -sf "$PROD_URL" > /dev/null; then
  die "Frontend not responding"
fi
echo "  ✓ Frontend OK"
VERIFIED=1

# --- Update external workers (Tailscale-connected GPU/CPU boxes) ---
# Pull-based: workers fetch jobs from Redis. Failure to update one host
# doesn't affect the gateway — others (and their existing containers)
# keep working.
#
# WORKER_HOSTS is space-separated entries of `host[:svc1,svc2,...]`,
# where the optional services list selects which services from
# docker-compose.worker.yml to bring up on that host (default: all four).
# WORKER_REDIS_URL (Tailscale-reachable) is distinct from the
# swarm-internal REDIS_URL used by in-VPS services.
#
# Example: WORKER_HOSTS="pc:kokoro-gpu,yolo-gpu cloudbox:kokoro-cpu"
#
# What a worker host has to provide: docs/infrastructure.md, External workers.
PINNED_COMPOSE=/etc/yapit/docker-compose.worker.yml

# Updates the services on the host; on failure, prints why on stdout.
update_workers() {
  local host="$1" svcs="$2" pinned rc=0 last
  pinned=$(ssh -o ConnectTimeout=10 "$host" "cat $PINNED_COMPOSE") || rc=$?
  if [ "$rc" = 255 ]; then echo "ssh failed"; return 1
  elif [ "$rc" != 0 ]; then echo "cannot read $PINNED_COMPOSE there"; return 1
  elif [ "$pinned" != "$(cat docker-compose.worker.yml)" ]; then
    echo "it pins another docker-compose.worker.yml (move the pin in its NixOS config)"
    return 1
  fi
  last=$(printf '%s\n' "$WORKER_REDIS_URL" \
    | ssh -o ConnectTimeout=10 "$host" "sudo -n /run/current-system/sw/bin/yapit-workers-update $svcs" 2>&1 \
    | tee >(cat >&2) | tail -n 1) || { echo "${last:-yapit-workers-update failed}"; return 1; }
}

WORKERS_BEHIND=""
for entry in ${WORKER_HOSTS:-}; do
  host="${entry%%:*}"
  svcs="${entry#*:}"; [ "$svcs" = "$entry" ] && svcs=""
  log "Updating workers on $host..."
  REASON="workers not updated: ${WORKERS_BEHIND}$host and any host after it: cut short"
  if why=$(update_workers "$host" "${svcs//,/ }"); then
    echo "  ✓ $host updated"
  else
    echo "  ✗ $host not updated (continuing): $why"
    WORKERS_BEHIND+="$host: $why; "
  fi
done
REASON="${WORKERS_BEHIND:+workers not updated: ${WORKERS_BEHIND%; }}"
[ -n "$WORKERS_BEHIND" ] || WORKERS_UPDATED=1

log "Removing unused images..."
ssh "$VPS_HOST" bash -s < scripts/prune-images.sh

[ "$WORKERS_UPDATED" = 1 ] || exit 1
