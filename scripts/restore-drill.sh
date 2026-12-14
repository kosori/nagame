#!/usr/bin/env bash
# Timed restore drill (#14): restic snapshot -> scratch Postgres -> verify.
#
# Order (spec): library files -> pg_dump restore OR rebuild-index ->
# Alembic upgrade head -> verify Item count + sample SHA-256.
#   MODE=dump    (default when a pg.dump is in the snapshot): pg_restore, then
#                alembic upgrade head (no-op at head), then verify.
#   MODE=rebuild: alembic upgrade head, rebuild-index from restored files only.
#
# Everything scratch lives under DRILL_DIR (default ./.drill-14, gitignored).
# The scratch Postgres is a throwaway container (PG_CONTAINER); nothing here
# touches the production stack. Duration is recorded vs the RTO 2h target in
# $DRILL_DIR/drill-result.json.
set -euo pipefail

cd "$(dirname "$0")/.."

DRILL_DIR="${DRILL_DIR:-$PWD/.drill-14}"
RESTORED="$DRILL_DIR/restored"
RESULT="$DRILL_DIR/drill-result.json"
PG_CONTAINER="${PG_CONTAINER:-nagame-drill14-pg}"
PG_IMAGE="${PG_IMAGE:-pgvector/pgvector:0.8.7-pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd}"
PG_PORT="${PG_PORT:-55434}"
PGUSER="${POSTGRES_USER:-nagame}"
PGPASS="${POSTGRES_PASSWORD:-drill-only-password}"
PGDB="${POSTGRES_DB:-nagame}"
MODE="${MODE:-}"
RTO_SECONDS=7200

now() { date +%s; }
t0="$(now)"
phase_start="$t0"
declare -A DUR=()
mark() {
	local t
	t="$(now)"
	DUR[$1]=$((t - phase_start))
	phase_start="$t"
	echo "[drill] $1: ${DUR[$1]}s"
}

command -v restic >/dev/null || { echo "error: restic not on PATH" >&2; exit 1; }
[ -n "${RESTIC_REPOSITORY:-}" ] || { echo "error: RESTIC_REPOSITORY unset" >&2; exit 1; }
[ -n "${RESTIC_PASSWORD_FILE:-}" ] && [ -f "$RESTIC_PASSWORD_FILE" ] || {
	echo "error: RESTIC_PASSWORD_FILE unset or missing" >&2
	exit 1
}

mkdir -p "$DRILL_DIR"
rm -rf "$RESTORED"
mkdir -p "$RESTORED"

echo "[drill] restic restore latest -> $RESTORED"
restic restore latest --target "$RESTORED"
mark restored_files

DUMP="$(find "$RESTORED" -name 'pg.dump' -type f | head -n1 || true)"
LIBRARY="$(dirname "$(find "$RESTORED" -type d -name items -path '*/items' | grep -v staging | head -n1)")"
[ -n "$LIBRARY" ] && [ -d "$LIBRARY/items" ] || {
	echo "error: restored library (items/) not found under $RESTORED" >&2
	exit 1
}
if [ -z "$MODE" ]; then
	if [ -n "$DUMP" ]; then MODE=dump; else MODE=rebuild; fi
fi
echo "[drill] library=$LIBRARY mode=$MODE dump=${DUMP:-<none>}"

echo "[drill] starting scratch Postgres ($PG_CONTAINER, port $PG_PORT)"
docker rm -f "$PG_CONTAINER" >/dev/null 2>&1 || true
docker run -d --name "$PG_CONTAINER" --shm-size=1gb \
	-e "POSTGRES_USER=$PGUSER" -e "POSTGRES_PASSWORD=$PGPASS" -e "POSTGRES_DB=$PGDB" \
	-p "$PG_PORT:5432" "$PG_IMAGE" >/dev/null
for _ in $(seq 1 30); do
	docker exec "$PG_CONTAINER" pg_isready -U "$PGUSER" -d "$PGDB" >/dev/null 2>&1 && break
	sleep 2
done
docker exec "$PG_CONTAINER" pg_isready -U "$PGUSER" -d "$PGDB" >/dev/null
mark pg_started

export DATABASE_URL="postgresql+psycopg://${PGUSER}:${PGPASS}@127.0.0.1:${PG_PORT}/${PGDB}"
export LIBRARY_PATH="$LIBRARY"

if [ "$MODE" = "dump" ]; then
	[ -n "$DUMP" ] && [ -s "$DUMP" ] || { echo "error: MODE=dump but no pg.dump in snapshot" >&2; exit 1; }
	echo "[drill] pg_restore $DUMP"
	docker exec -i "$PG_CONTAINER" pg_restore -U "$PGUSER" -d "$PGDB" --no-owner <"$DUMP"
	mark dump_restored
	echo "[drill] alembic upgrade head (no-op expected at head)"
	(cd apps/api && uv run alembic upgrade head)
	mark alembic_head
elif [ "$MODE" = "rebuild" ]; then
	echo "[drill] alembic upgrade head (fresh schema)"
	(cd apps/api && uv run alembic upgrade head)
	mark alembic_head
	echo "[drill] rebuild-index from restored library files only"
	(cd apps/api && uv run nagame rebuild-index)
	mark rebuilt_index
else
	echo "error: MODE must be dump|rebuild, got: $MODE" >&2
	exit 1
fi

echo "[drill] verifying counts + sample SHA-256"
META_COUNT="$(find "$LIBRARY/items" -name 'meta.json' -type f | wc -l | tr -d ' ')"
DB_COUNT="$(docker exec "$PG_CONTAINER" psql -U "$PGUSER" -d "$PGDB" -Atc 'select count(*) from items')"
SAMPLE_META="$(find "$LIBRARY/items" -name 'meta.json' -type f | sort | head -n1)"
SAMPLE_FILE="$(dirname "$SAMPLE_META")/$(ls "$(dirname "$SAMPLE_META")" | grep -E '^original\.' | head -n1)"
SAMPLE_EXPECTED="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$SAMPLE_META")"
SAMPLE_ACTUAL="$(sha256sum "$SAMPLE_FILE" | cut -d' ' -f1)"
SAMPLE_OK="$([ "$SAMPLE_EXPECTED" = "$SAMPLE_ACTUAL" ] && echo true || echo false)"
VERIFY_OK="$([ "$META_COUNT" = "$DB_COUNT" ] && [ "$SAMPLE_OK" = "true" ] && echo true || echo false)"
mark verified

total=$(( $(now) - t0 ))
cat >"$RESULT" <<JSON
{
  "mode": "$MODE",
  "meta_count": $META_COUNT,
  "db_count": $DB_COUNT,
  "sample_sha256_ok": $SAMPLE_OK,
  "sample_sha256": "$SAMPLE_ACTUAL",
  "phases_seconds": {
    "restored_files": ${DUR[restored_files]:-0},
    "pg_started": ${DUR[pg_started]:-0},
    "dump_restored": ${DUR[dump_restored]:-0},
    "alembic_head": ${DUR[alembic_head]:-0},
    "rebuilt_index": ${DUR[rebuilt_index]:-0},
    "verified": ${DUR[verified]:-0}
  },
  "total_seconds": $total,
  "rto_seconds": $RTO_SECONDS,
  "within_rto": $([ "$total" -le "$RTO_SECONDS" ] && echo true || echo false),
  "pass": $VERIFY_OK
}
JSON
cat "$RESULT"

if [ "${KEEP_SCRATCH:-0}" != "1" ]; then
	docker rm -f "$PG_CONTAINER" >/dev/null
	echo "[drill] scratch Postgres removed (KEEP_SCRATCH=1 to inspect)"
fi

[ "$VERIFY_OK" = "true" ] || { echo "[drill] FAIL: counts/sample mismatch" >&2; exit 1; }
echo "[drill] PASS in ${total}s (RTO ${RTO_SECONDS}s); result: $RESULT"
