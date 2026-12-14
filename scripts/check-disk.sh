#!/usr/bin/env bash
# Disk-alert probe (#14): polls /diskz (the #10 75%/85% guardrails).
# Exit 0 = ok, 1 = warn (>=75%), 2 = critical (>=85%) or probe unreachable.
# Wire a systemd timer or cron to this script; nonzero exit is the alert
# signal (see docs/ops/production-exposure.md for the example units).
#
# CHECK_DISK_MODE (explicit, no auto-detection; systemd sets it in prod):
#   http  dev default: curl ${BASE_URL:-http://localhost:8080}/diskz
#   exec  prod (no published ports): python urllib probe inside the api
#         container over loopback, via docker compose exec (healthcheck
#         pattern), reading the 503 body on critical.
# COMPOSE_FILE defaults to infra/compose.yaml relative to the cwd (the
# systemd unit sets WorkingDirectory to the repo root on the VPS).
# P6: /diskz full byte detail needs read scope. Set NAGAME_DISKZ_TOKEN to a
# read-scoped API token for the full body; unset, the probe gets coarse
# {level} only (still enough for the exit-code alert). In http mode it is
# sent as a Bearer header; in exec mode it is passed into the container
# via `docker compose exec -e` only when set.
set -euo pipefail

CHECK_DISK_MODE="${CHECK_DISK_MODE:-http}"
BASE_URL="${BASE_URL:-http://localhost:8080}"
COMPOSE_FILE="${COMPOSE_FILE:-infra/compose.yaml}"

case "$CHECK_DISK_MODE" in
http | exec) ;;
*)
  echo "[check-disk] invalid CHECK_DISK_MODE: $CHECK_DISK_MODE (expected exec|http)" >&2
  exit 2
  ;;
esac

if [ "$CHECK_DISK_MODE" = "exec" ]; then
  # Compose interpolation (:? on POSTGRES_PASSWORD) needs the repo-root
  # .env, same --env-file the mise compose-up task passes. Prefer the
  # .env beside the compose file's repo root, then ./.; skip entirely
  # when neither exists (synthetic compose files need no env file).
  compose_args=()
  if [ -n "${COMPOSE_ENV_FILE:-}" ]; then
    compose_args=(--env-file "$COMPOSE_ENV_FILE")
  elif [ -f "$(dirname "$COMPOSE_FILE")/../.env" ]; then
    compose_args=(--env-file "$(dirname "$COMPOSE_FILE")/../.env")
  elif [ -f ".env" ]; then
    compose_args=(--env-file ".env")
  fi

  exec_args=()
  if [ -n "${NAGAME_DISKZ_TOKEN:-}" ]; then
    exec_args=(-e "NAGAME_DISKZ_TOKEN=${NAGAME_DISKZ_TOKEN}")
  fi

  # Inner probe prints "<body>\n<code>" like curl -w, and exits 0 even on
  # HTTP 503 (body read from HTTPError); transport failures exit 3.
  if ! response="$(docker compose "${compose_args[@]}" -f "$COMPOSE_FILE" exec -T "${exec_args[@]}" api python -c '
import os
import sys
import urllib.error
import urllib.request

req = urllib.request.Request("http://localhost:8000/diskz")
token = os.environ.get("NAGAME_DISKZ_TOKEN", "")
if token:
    req.add_header("Authorization", "Bearer " + token)
try:
    with urllib.request.urlopen(req, timeout=5) as resp:
        body = resp.read().decode("utf-8", "replace")
        code = resp.status
except urllib.error.HTTPError as exc:
    body = exc.read().decode("utf-8", "replace")
    code = exc.code
except Exception as exc:
    print("probe error: %s" % exc, file=sys.stderr)
    sys.exit(3)
print(body)
print(code)
')"; then
    echo "[check-disk] probe unreachable: exec into api via $COMPOSE_FILE failed" >&2
    exit 2
  fi
  code="$(tail -n1 <<<"$response")"
  body="$(sed '$d' <<<"$response")"
  if [ -z "$code" ] || [ -z "$body" ]; then
    echo "[check-disk] probe unreachable: empty response from api via $COMPOSE_FILE" >&2
    exit 2
  fi
  echo "[check-disk] exec api /diskz -> HTTP $code $body"
else
  curl_auth=()
  if [ -n "${NAGAME_DISKZ_TOKEN:-}" ]; then
    curl_auth=(-H "Authorization: Bearer ${NAGAME_DISKZ_TOKEN}")
  fi
  if ! response="$(curl -s -w '\n%{http_code}' "${curl_auth[@]}" "${BASE_URL}/diskz")"; then
    echo "[check-disk] probe unreachable: curl ${BASE_URL}/diskz failed" >&2
    exit 2
  fi
  code="$(tail -n1 <<<"$response")"
  body="$(sed '$d' <<<"$response")"
  if [ -z "$code" ] || [ -z "$body" ] || [ "$code" = "000" ]; then
    echo "[check-disk] probe unreachable: empty response from ${BASE_URL}/diskz" >&2
    exit 2
  fi
  echo "[check-disk] GET ${BASE_URL}/diskz -> HTTP $code $body"
fi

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
