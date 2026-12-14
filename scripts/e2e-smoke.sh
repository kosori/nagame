#!/usr/bin/env bash
# Playwright smoke harness (#15): migrate -> truncate -> create-owner
# (CLI) -> build web -> API + vite preview -> 3 golden paths.
# Requires DATABASE_URL pointing at a DISPOSABLE pgvector Postgres
# (CI service DB `nagame_e2e`; locally any scratch DB). No worker is
# started on purpose: preview jobs stay queued, which is exactly what
# golden path 3 asserts visibility of, deterministically.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$ROOT/apps/web/.e2e/browsers}"
export E2E_USERNAME="${E2E_USERNAME:-e2e-owner}"
export E2E_PASSWORD="${E2E_PASSWORD:-correct horse battery staple}"
export LIBRARY_PATH="$ROOT/.e2e/library"
export INBOX_PATH="$ROOT/.e2e/inbox"
: "${DATABASE_URL:?set DATABASE_URL to a disposable e2e Postgres URL}"

rm -rf "$LIBRARY_PATH" "$INBOX_PATH"
mkdir -p "$LIBRARY_PATH" "$INBOX_PATH"

echo "==> truncate (except alembic_version) + migrate (deterministic reruns)"
(cd apps/api && uv run python - <<'PY'
import os
from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"])
with engine.begin() as conn:
    tables = [
        row[0]
        for row in conn.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
            )
        )
    ]
    if tables:
        conn.execute(text("TRUNCATE " + ", ".join(tables) + " CASCADE"))
print(f"truncated {len(tables)} tables")
PY
)
(cd apps/api && uv run alembic upgrade head)

echo "==> create owner via CLI (service fallback when no tty for getpass)"
if ! (cd apps/api && printf '%s\n%s\n%s\n' "$E2E_USERNAME" "$E2E_PASSWORD" "$E2E_PASSWORD" \
	| uv run nagame create-owner); then
	(cd apps/api && uv run python - <<'PY'
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from nagame import auth_service

engine = create_engine(os.environ["DATABASE_URL"])
Session = sessionmaker(bind=engine, expire_on_commit=False)
try:
    with Session() as db:
        auth_service.create_owner(
            db,
            os.environ["E2E_USERNAME"],
            os.environ["E2E_PASSWORD"],
        )
except auth_service.OwnerExistsError:
    pass
print("owner ready (service fallback)")
PY
)
fi

echo "==> build web (production: SW precache injection runs)"
(cd apps/web && bun run build)

echo "==> start API + vite preview"
(cd apps/api && uv run uvicorn nagame.main:app --host 127.0.0.1 --port 8000) &
API_PID=$!
(cd apps/web && bunx vite preview --port 4173) &
WEB_PID=$!
cleanup() {
	kill "$API_PID" "$WEB_PID" 2>/dev/null || true
	wait "$API_PID" "$WEB_PID" 2>/dev/null || true
}
trap cleanup EXIT

for attempt in $(seq 1 30); do
	if curl -fsS http://127.0.0.1:8000/readyz >/dev/null 2>&1 \
		&& curl -fsS http://localhost:4173/ >/dev/null 2>&1; then
		break
	fi
	if [ "$attempt" = 30 ]; then
		echo "servers did not become ready" >&2
		exit 1
	fi
	sleep 1
done

echo "==> playwright (chromium, 3 golden paths)"
(cd apps/web && bunx playwright test)
