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
#   (neither set: defaults to infra/compose.yaml when present, logged)
# LIBRARY_PATH: a host directory is used as-is. The container path
# (/var/lib/nagame/library, as set in .env/compose) or a path that does not
# exist on the host is resolved to the library volume's host mountpoint via
# `docker volume inspect` (volume: $VOLUME_NAME, else <compose project>_library,
# else nagame_library) and the resolution is logged — never guessed silently.
# The models volume is intentionally NOT backed up: models are registry-pinned
# and re-downloadable (SHA-256 verified at load). AI sidecars under the library
# (per-Item `ai/`, ADR 0006) ARE backed up: they are truth, never recomputed.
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

# Container-side library mount (infra/compose.yaml: library:/var/lib/nagame/library).
CONTAINER_LIBRARY_PATH="/var/lib/nagame/library"

# Echoes the compose project name for a compose file: $COMPOSE_PROJECT_NAME,
# else the top-level `name:` key, else the compose file's directory basename
# (compose's own default), else "nagame".
compose_project_name() {
	local file="${1:-}"
	if [ -n "${COMPOSE_PROJECT_NAME:-}" ]; then
		echo "$COMPOSE_PROJECT_NAME"
	elif [ -n "$file" ] && [ -f "$file" ]; then
		local name
		name="$(sed -n 's/^name:[[:space:]]*\([^[:space:]#]*\).*/\1/p' "$file" | head -n1)"
		if [ -n "$name" ]; then
			echo "$name"
		else
			basename "$(dirname "$file")"
		fi
	else
		echo "nagame"
	fi
}

# Resolves the DB source up front (before any work): DB_CONTAINER wins, then
# COMPOSE_FILE, then the in-repo default infra/compose.yaml. Logs the choice.
DB_SOURCE_DESC=""
if [ -n "${DB_CONTAINER:-}" ]; then
	DB_SOURCE_DESC="docker exec $DB_CONTAINER pg_dump"
	log "db source: DB_CONTAINER=$DB_CONTAINER"
elif [ -n "${COMPOSE_FILE:-}" ]; then
	if [ ! -f "$COMPOSE_FILE" ]; then
		if [ "$DRY_RUN" = "1" ]; then
			echo "[backup] warning: COMPOSE_FILE not found: $COMPOSE_FILE (dry-run only)" >&2
		else
			echo "error: COMPOSE_FILE not found: $COMPOSE_FILE" >&2
			exit 1
		fi
	fi
	DB_SOURCE_DESC="docker compose -f $COMPOSE_FILE exec db pg_dump"
	log "db source: COMPOSE_FILE=$COMPOSE_FILE (compose project $(compose_project_name "$COMPOSE_FILE"))"
elif [ -f "infra/compose.yaml" ]; then
	COMPOSE_FILE="infra/compose.yaml"
	DB_SOURCE_DESC="docker compose -f $COMPOSE_FILE exec db pg_dump"
	log "db source: DB_CONTAINER/COMPOSE_FILE unset; defaulting to COMPOSE_FILE=$COMPOSE_FILE"
elif [ "$DRY_RUN" = "1" ]; then
	echo "[backup] warning: no DB source (set DB_CONTAINER or COMPOSE_FILE) (dry-run only)" >&2
else
	echo "error: set DB_CONTAINER or COMPOSE_FILE" >&2
	exit 1
fi
if [ "$DRY_RUN" != "1" ] && [ -n "${DB_CONTAINER:-}" ]; then
	docker container inspect "$DB_CONTAINER" >/dev/null 2>&1 || {
		echo "error: DB_CONTAINER not found (docker container inspect failed): $DB_CONTAINER" >&2
		exit 1
	}
fi

# Resolves LIBRARY_PATH on the host: an existing host directory is used as-is;
# the container path (or any nonexistent path, e.g. from .env) falls back to
# the library volume's host mountpoint. The volume tried and the resolved
# path are always logged.
orig_library="${LIBRARY_PATH:-}"
if [ -n "$orig_library" ] && [ "$orig_library" != "$CONTAINER_LIBRARY_PATH" ] && [ -d "$orig_library" ]; then
	log "library (host path as configured): $LIBRARY_PATH"
else
	suffix=""
	case "$orig_library" in
		"$CONTAINER_LIBRARY_PATH"/*) suffix="${orig_library#"$CONTAINER_LIBRARY_PATH"}" ;;
		""|"$CONTAINER_LIBRARY_PATH") suffix="" ;;
		*)
			echo "[backup] warning: LIBRARY_PATH '$orig_library' is not under the container mount $CONTAINER_LIBRARY_PATH and does not exist on the host; using the volume root" >&2
			;;
	esac
	candidates=()
	[ -n "${VOLUME_NAME:-}" ] && candidates+=("$VOLUME_NAME")
	candidates+=("$(compose_project_name "${COMPOSE_FILE:-}")_library")
	candidates+=("nagame_library")
	resolved_mount=""
	volume_used=""
	tried=" "
	for volume in "${candidates[@]}"; do
		case "$tried" in *" $volume "*) continue ;; esac
		tried="$tried$volume "
		mountpoint="$(docker volume inspect -f '{{.Mountpoint}}' "$volume" 2>/dev/null || true)"
		if [ -n "$mountpoint" ] && [ -d "$mountpoint" ]; then
			resolved_mount="$mountpoint"
			volume_used="$volume"
			break
		fi
	done
	tried_volumes="${tried# }"
	tried_volumes="${tried_volumes% }"
	if [ -n "$resolved_mount" ]; then
		LIBRARY_PATH="$resolved_mount$suffix"
		log "LIBRARY_PATH '${orig_library:-<unset>}' is a container path or missing on host; resolved via docker volume '$volume_used' -> $LIBRARY_PATH"
	elif [ "$DRY_RUN" = "1" ]; then
		echo "[backup] warning: LIBRARY_PATH '${orig_library:-<unset>}' unresolved on host (dry-run only; tried volumes: ${tried_volumes}); plan will show it as-is" >&2
		LIBRARY_PATH="${orig_library:-$CONTAINER_LIBRARY_PATH}"
	else
		echo "error: cannot resolve host library path for LIBRARY_PATH '${orig_library:-<unset>}' (tried volumes: ${tried_volumes} via docker volume inspect); set LIBRARY_PATH to the host mountpoint or VOLUME_NAME to the library volume" >&2
		exit 1
	fi
fi
if [ -d "$LIBRARY_PATH" ]; then
	:
elif [ "$DRY_RUN" = "1" ]; then
	echo "[backup] warning: LIBRARY_PATH not a directory (dry-run only): $LIBRARY_PATH" >&2
else
	echo "error: LIBRARY_PATH unset or not a directory: ${LIBRARY_PATH:-<unset>}" >&2
	exit 1
fi

if [ "$DRY_RUN" != "1" ]; then
	command -v restic >/dev/null || { echo "error: restic not on PATH" >&2; exit 1; }
	[ -n "${RESTIC_REPOSITORY:-}" ] || { echo "error: RESTIC_REPOSITORY unset" >&2; exit 1; }
	[ -n "${RESTIC_PASSWORD_FILE:-}" ] && [ -f "$RESTIC_PASSWORD_FILE" ] || {
		echo "error: RESTIC_PASSWORD_FILE unset or missing" >&2
		exit 1
	}
fi

[ "$DRY_RUN" = "1" ] || mkdir -p "$WORKDIR"
trap 'rm -f "$DUMP"' EXIT

# Compose env-file discovery (like check-disk.sh exec mode): compose
# interpolation (:? on POSTGRES_PASSWORD) needs the .env — ad-hoc/mise
# runs outside systemd otherwise fail-fast at interpolation. Prefer the
# COMPOSE_ENV_FILE override, then the .env beside the compose file's
# repo root, then ./.; skip entirely when neither exists.
compose_args=()
if [ -n "${COMPOSE_FILE:-}" ] && [ -n "${COMPOSE_ENV_FILE:-}" ]; then
	compose_args=(--env-file "$COMPOSE_ENV_FILE")
	log "compose env file: COMPOSE_ENV_FILE=$COMPOSE_ENV_FILE"
elif [ -n "${COMPOSE_FILE:-}" ] && [ -f "$(dirname "$COMPOSE_FILE")/../.env" ]; then
	compose_args=(--env-file "$(dirname "$COMPOSE_FILE")/../.env")
	log "compose env file: $(dirname "$COMPOSE_FILE")/../.env (beside compose file repo root)"
elif [ -n "${COMPOSE_FILE:-}" ] && [ -f ".env" ]; then
	compose_args=(--env-file ".env")
	log "compose env file: .env (repo root)"
fi

# 1. Consistent pg_dump snapshot FIRST (custom format).
log "pg_dump -> $DUMP"
if [ "${DRY_RUN:-0}" = "1" ]; then
	echo "[dry-run] pg_dump (custom format) via ${DB_SOURCE_DESC:-<no db source>} > $DUMP"
else
	if [ -n "${DB_CONTAINER:-}" ]; then
		docker exec "$DB_CONTAINER" pg_dump \
			-U "${POSTGRES_USER:-nagame}" -d "${POSTGRES_DB:-nagame}" -Fc >"$DUMP"
	elif [ -n "${COMPOSE_FILE:-}" ]; then
		docker compose "${compose_args[@]}" -f "$COMPOSE_FILE" exec -T db pg_dump \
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
