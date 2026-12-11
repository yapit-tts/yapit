#!/usr/bin/env bash
# Removes every image on this host that no running container uses.
# Runs on the VPS: deploy.sh feeds it over ssh after each deploy.
#
# `docker image prune -a` keeps them: Swarm counts every pulled digest of a
# service's tag as in use, so superseded `:latest` digests would pile up.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: prune-images.sh [--dry-run]

Removes stopped containers, then every image no running container uses,
and prints each image reference it removes.

  --dry-run   Remove nothing; list what a real run would remove.

From a checkout:  ssh "$VPS_HOST" bash -s -- --dry-run < scripts/prune-images.sh
EOF
}

DRY_RUN=0
case "${1:-}" in
  "") ;;
  --dry-run) DRY_RUN=1 ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

[ "$DRY_RUN" = 1 ] || docker container prune -f >/dev/null

RUNNING=$(docker ps -q | xargs -r docker inspect --format '{{.Image}}' | sort -u)
UNUSED=$(docker images --no-trunc --format '{{.ID}}' | sort -u | comm -23 - <(echo "$RUNNING"))

[ -n "$UNUSED" ] || { echo "No unused images"; exit 0; }

docker images --no-trunc --format '{{.ID}}\t{{.Repository}}:{{.Tag}}\t{{.Size}}' \
  | grep -F -f <(echo "$UNUSED") \
  | sed "s/^sha256:\(.\{12\}\)[^\t]*/$([ "$DRY_RUN" = 1 ] && echo 'would remove' || echo 'removing')  \1/"

[ "$DRY_RUN" = 1 ] && exit 0

FAILED=0
for id in $UNUSED; do
  docker rmi -f "$id" >/dev/null 2>&1 || { echo "  could not remove ${id:7:12}" >&2; FAILED=$((FAILED + 1)); }
done
echo "Removed $(( $(echo "$UNUSED" | wc -l) - FAILED )) unused image(s)"
