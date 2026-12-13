#!/usr/bin/env bash
# Disk-alert probe (#14): polls /diskz (the #10 75%/85% guardrails).
# Exit 0 = ok, 1 = warn (>=75%), 2 = critical (>=85%). Wire a systemd timer
# or cron to this script; nonzero exit is the alert signal (see
# docs/ops/production-exposure.md for the example units).
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8080}"
# P6: /diskz full byte detail needs read scope. Set NAGAME_DISKZ_TOKEN to a
# read-scoped API token for the full body; unset, the probe gets coarse
# {level} only (still enough for the exit-code alert). Localhost-internal
# use may also rely on an Owner session cookie via --cookie if preferred.
curl_auth=()
if [ -n "${NAGAME_DISKZ_TOKEN:-}" ]; then
  curl_auth=(-H "Authorization: Bearer ${NAGAME_DISKZ_TOKEN}")
fi
response="$(curl -s -w '\n%{http_code}' "${curl_auth[@]}" "${BASE_URL}/diskz")"
code="$(tail -n1 <<<"$response")"
body="$(sed '$d' <<<"$response")"
echo "[check-disk] GET ${BASE_URL}/diskz -> HTTP $code $body"

# Parse level from either the success body or the {"detail": {...}} 503 body.
level="$(BODY="$body" python3 - <<'PY'
import json, os
doc = json.loads(os.environ["BODY"])
if isinstance(doc, dict) and "detail" in doc:
    doc = doc["detail"]
print(doc.get("level", "unknown"))
PY
)"

case "$level" in
ok) exit 0 ;;
warn) echo "[check-disk] WARN: library disk >=75% used" >&2; exit 1 ;;
critical) echo "[check-disk] CRITICAL: library disk >=85% used" >&2; exit 2 ;;
*) echo "[check-disk] unknown level: $level (HTTP $code)" >&2; exit 2 ;;
esac
