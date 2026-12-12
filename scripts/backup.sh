#!/usr/bin/env bash
# Nightly nagame backup (#14): pg_dump FIRST (consistent snapshot), then the
# library directory (sidecars are truth and are kept; only caches excluded)
# into restic. Retention 7 daily / 4 weekly / 6 monthly.
#
# Target is env-driven. Production (B2 via S3-compatible endpoint):
#   RESTIC_REPOSITORY=s3:https://s3.<region>.backblazeb2.com/<bucket>
#   AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... AWS_DEFAULT_REGION=...
#   RESTIC_PASSWORD_FILE=/path/to/restic-password   # also stored in a password manager
# Local/file proof (restore drill):
#   RESTIC_REPOSITORY=/path/to/restic-repo
#
# DB source (one of):
#   DB_CONTAINER=<pg container>          drill / ad-hoc containers
#   COMPOSE_FILE=infra/compose.yaml      production: `docker compose exec db`
# LIBRARY_PATH defaults to the nagame_library named-volume mountpoint.
# The models volume is intentionally NOT backed up: models are registry-pinned
# and re-downloadable (SHA-256 verified at load). AI sidecars under the library
# (`ai/` per-Item + library/ai/) ARE backed up: they are truth, never recomputed.
#
# DRY_RUN=1 prints the plan and touches nothing.
set -euo pipefail

cd "$(dirname "$0")/.."

DRY_RUN="${DRY_RUN:-0}"
WORKDIR="${BACKUP_WORKDIR:-$PWD/.backup-work}"
DUMP="$WORKDIR/pg.dump"
TAG="${BACKUP_TAG:-nagame}"
SKIP_FORGET="${SKIP_FORGET:-0}"

log() { echo "[backup] $*"; }
run() {
	if [ "$DRY_RUN" = "1" ]; then echo "[dry-run] $*"; else "$@"; fi
}

if [ -z "${LIBRARY_PATH:-}" ]; then
	volume="${VOLUME_NAME:-nagame_library}"
	LIBRARY_PATH="$(docker volume inspect -f '{{.Mountpoint}}' "$volume" 2>/dev/null || true)"
fi
[ -n "${LIBRARY_PATH:-}" ] && [ -d "$LIBRARY_PATH" ] || {
	echo "error: LIBRARY_PATH unset or not a directory: ${LIBRARY_PATH:-<unset>}" >&2
	exit 1
}

if [ "$DRY_RUN" != "1" ]; then
	command -v restic >/dev/null || { echo "error: restic not on PATH" >&2; exit 1; }
	[ -n "${RESTIC_REPOSITORY:-}" ] || { echo "error: RESTIC_REPOSITORY unset" >&2; exit 1; }
	[ -n "${RESTIC_PASSWORD_FILE:-}" ] && [ -f "$RESTIC_PASSWORD_FILE" ] || {
		echo "error: RESTIC_PASSWORD_FILE unset or missing" >&2
		exit 1
	}
fi

mkdir -p "$WORKDIR"
trap 'rm -f "$DUMP"' EXIT

# 1. Consistent pg_dump snapshot FIRST (custom format).
log "pg_dump -> $DUMP"
if [ "${DRY_RUN:-0}" = "1" ]; then
	echo "[dry-run] pg_dump (custom format) from ${DB_CONTAINER:-compose db} > $DUMP"
else
	if [ -n "${DB_CONTAINER:-}" ]; then
		docker exec "$DB_CONTAINER" pg_dump \
			-U "${POSTGRES_USER:-nagame}" -d "${POSTGRES_DB:-nagame}" -Fc >"$DUMP"
	elif [ -n "${COMPOSE_FILE:-}" ]; then
		docker compose -f "$COMPOSE_FILE" exec -T db pg_dump \
			-U "${POSTGRES_USER:-nagame}" -d "${POSTGRES_DB:-nagame}" -Fc >"$DUMP"
	else
		echo "error: set DB_CONTAINER or COMPOSE_FILE" >&2
		exit 1
	fi
	test -s "$DUMP" || { echo "error: pg_dump produced an empty file" >&2; exit 1; }
fi

# 2. restic backup: dump + library. Exclude caches only.
log "restic backup (repo=${RESTIC_REPOSITORY:-<dry-run>}, library=$LIBRARY_PATH)"
if [ "$DRY_RUN" != "1" ]; then
	restic snapshots >/dev/null 2>&1 || restic init
fi
run restic backup "$DUMP" "$LIBRARY_PATH" \
	--tag "$TAG" \
	--exclude '*/.cache' \
	--exclude '*/__pycache__'

# 3. Retention 7d / 4w / 6m.
if [ "$SKIP_FORGET" != "1" ]; then
	log "restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune"
	run restic forget --tag "$TAG" \
		--keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune
fi

log "done (local dump copy removed; the snapshot in restic is the copy that counts)"
