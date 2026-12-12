#!/usr/bin/env bash
# Regenerate OpenAPI + TS client; fail if regeneration is not committed.
# git status --porcelain (not git diff) so untracked generated files fail too.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd apps/api && uv run python -m nagame.export_openapi)
bun run gen:api
status="$(git status --porcelain -- apps/api/openapi.json packages/api-client/src)"
if [ -n "$status" ]; then
	echo "API client drift detected — regenerate and commit:" >&2
	echo "$status" >&2
	exit 1
fi
echo "API client in sync."
