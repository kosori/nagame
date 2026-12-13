# Production exposure runbook (#14)

## Topology

```
browser/agent ──HTTPS──▶ Cloudflare edge (Access) ──Tunnel (outbound)──▶
cloudflared ──▶ caddy:80 ──▶ api:8000        (SPA from webdist via Caddy)
```

- One profile: Cloudflare Tunnel + Access, media included (ADR 0001).
  No direct public origin in v1; exposure stays swappable behind Caddy.
- Prod boot:
  `docker compose --env-file .env -f infra/compose.yaml -f infra/compose.prod.yaml --profile prod up -d`
  The prod override resets Caddy's published dev port, so **no app ports are
  published** — the only egress is cloudflared's outbound tunnel. Verified:
  merged `config` contains zero `published:` ports.
- Secrets only via the repo-root `.env` (chmod 600) through `env_file`;
  nothing secret in `infra/compose.prod.yaml`. `/docs` is off in prod
  (`docs_url=None` in the app factory).

## Caddy duties (`infra/Caddyfile`, `caddy validate` passes)

- Constant entrypoint; per-prefix handles proxy to the API: `/healthz`,
  `/readyz`, `/diskz`, `/media/*`, `/auth/*`, `/search*`, `/smart-folders*`,
  `/folders*`, `/jobs/*`, `/imports*`, `/tags*`, and bare `/s` + `/s/*`
  (share links, `Referrer-Policy: no-referrer`). Paths shared with SPA
  pages use not-a-document matchers (`not header_regexp Accept
  (?i)text/html`): `@apiJson` (`^/items/[^/]+$` non-document fetches) and
  `@trashApi` (`/trash*` non-document) proxy only fetches, so document
  navigations fall through to the SPA shell; `@itemsAction`
  (`^/items/(bulk|[^/]+/(trash|restore|original)).*$`) is always an API
  call, never a document. Everything else serves the SPA (`webdist`) with
  `try_files {path} /index.html` client-side-routing fallback. There is
  no `/api/*` prefix.
- Security headers: CSP without prod `unsafe-eval` or `unsafe-inline`
  scripts (`script-src 'self'`), `nosniff`, `X-Frame-Options DENY` +
  `frame-ancestors 'none'`, HSTS, `Referrer-Policy` (`strict-origin-when-
  cross-origin`, `no-referrer` on `/s/*`), `Permissions-Policy` deny camera/
  mic/geolocation, `Server` stripped.
- Uploads: `request_body max_size 1GB` (matches the app's 1 GiB/file cap)
  plus server `read_header`/`idle` timeouts.
- Header trust/strip: the six Cloudflare Access request headers
  `Cf-Access-Jwt-Assertion`, `Cf-Access-Authenticated-User-Email`,
  `Cf-Access-Authenticated-User-Id`, `Cf-Access-Client-Id`,
  `Cf-Access-Client-Secret`, and `Cf-Access-Token` are stripped at Caddy
  and never forwarded — app auth is authoritative, Access is only an outer
  gate, so a spoofed assertion can never become app identity. Known
  residual: the `CF_Authorization` cookie is not stripped (cookie surgery
  out of scope); the app never reads it.
  `X-Forwarded-*` is honored only via `trusted_proxies` (private bridge
  ranges); in prod the only peer is cloudflared on `nagame-net`, and no
  origin port is published for a client to spoof from.
- Locally-managed tunnel shape: `infra/cloudflared-ingress.example.yaml`.
  The deployed service uses a remotely-managed tunnel (`TUNNEL_TOKEN`);
  configure the same ingress hostnames in the dashboard.

## Access apps (dashboard setup — requires real Cloudflare credentials)

1. **Main app** on the app hostname (e.g. `nagame.example.com`): policy =
   Owner identity only (email/IdP). This is the outer gate for the app and
   all media.
2. **Share app — separate Access application** scoped to `/s/*` only on the
   shares hostname: policy = Allow everyone. Slug secrecy + optional share
   password + rate limiting still apply in the app. Scoping matters: the
   bypass must cover `/s/*` (and bare `/s`, see below) and nothing else.
3. **Service tokens** for script/agent access: a per-device service token
   passes Access without a browser redirect; the nagame API token remains
   the real credential (double auth for extension/agent paths).

**Status: not yet run against real Cloudflare** — no tunnel token or Access
credentials were available during implementation. The matrix below is the
verification to run once credentials exist; do not record it as passed
until it has been executed.

## Curl verification matrix (runbook — requires real CF/Access)

| #   | request                                                                    | expected                                                                                                      |
| --- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| 1   | `curl -i https://nagame.example.com/` (no credentials)                     | 302 → Cloudflare Access login                                                                                 |
| 2   | same, with `CF-Access-Client-Id` / `CF-Access-Client-Secret` service token | 200, no redirect (app itself may 302 to login — that's the app, not Access)                                   |
| 3   | `curl -i https://shares.example.com/s/<slug>` (no credentials)             | reaches the app (no Access redirect); slug/password rules apply                                               |
| 4   | `curl -i https://shares.example.com/s` (bare `/s`)                         | reaches the app (404/route), **no redirect loop** — confirm the bypass app covers bare `/s` as well as `/s/*` |
| 5   | `curl -i https://shares.example.com/auth/me` (no credentials)              | Access redirect — bypass is scoped to `/s` prefix only                                                        |
| 6   | `curl -H 'Range: bytes=0-1023' …/media/items/<id>/original` with session    | 206 partial content                                                                                           |
| 7   | `curl -i https://nagame.example.com/docs`                                  | Access gate, then app 404 (`/docs` off in prod)                                                               |

## Disk alerts (75% warn / 85% critical)

The thresholds live in one place (`disk_status` in the app, ticket #10:
75% warn reported, ≥85% refuses writes). Capacity envelope: see README
"Capacity". Ops surfaces:

- `GET /diskz` — full `{level, used_percent, free_bytes, total_bytes}` for
  read-scoped callers (Owner session or a token covering `read`); coarse
  `{level}`-only for unauthenticated callers (P6 — no byte detail leaks,
  alerting still works). 503 at critical either way so plain pollers
  alarm, 200 with `level:"warn"` at warn. Caddy passes `/diskz` through.
- `scripts/check-disk.sh` — exit 0 ok / 1 warn / 2 critical (also 2, with a
  distinct `probe unreachable` message, when the probe cannot reach the
  API at all). Mode is explicit via `CHECK_DISK_MODE` (no auto-detection):
  prod sets `exec`, which probes `/diskz` inside the api container over
  loopback via `docker compose exec` (the prod topology publishes no host
  ports, so there is nothing to curl on the host); dev defaults to `http`
  against `BASE_URL`. Set `NAGAME_DISKZ_TOKEN` to a read-scoped token for
  the full body (passed into the container via `exec -e` in exec mode);
  unset gets coarse `{level}` (enough for the exit-code alert). Wire a timer:

```ini
# /etc/systemd/system/nagame-disk.service
[Service]
Type=oneshot
WorkingDirectory=/opt/nagame
ExecStart=/usr/bin/bash scripts/check-disk.sh
Environment=CHECK_DISK_MODE=exec

# /etc/systemd/system/nagame-disk.timer
[Timer]
OnCalendar=hourly
Persistent=true
```

- Filled-filesystem test: threshold behavior is covered at the seam by unit
  tests with synthetic usage vectors (749/750/849/850 per mille) plus
  `/diskz` endpoint tests at ok/warn/critical; a real-fill test on the VPS
  (fallocate a filler file on a scratch-sized filesystem to just past 75%
  then 85%, confirm warn→critical) is a pre-launch runbook step — it was not
  executed against a real filled filesystem here.
