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

## Release images, GHCR, scanning, digest pins (#41)

- **Release workflow** (`.github/workflows/release.yml`): on `v*.*.*` tags,
  or manually via `workflow_dispatch`. Dispatch builds from the ref selected
  in the GitHub UI — empty `tag` input pushes `sha-<short>` tags only; a
  `tag` input (e.g. `v0.0.0-test`) also pushes that raw tag name (naming
  only: no git tag is created). Both images publish to GHCR on
  `ubuntu-24.04-arm` as `linux/arm64` only:
  `ghcr.io/kosori/nagame-api` (context `apps/api`,
  `infra/Dockerfile.api`) and `ghcr.io/kosori/nagame-web` (context `.`,
  `infra/Dockerfile.web`). Tag scheme: `X.Y.Z`, `X.Y`, `sha-<short>`
  (+ the dispatch raw tag when given); no `latest`. The workflow writes
  both digests to the run summary and a `release-digests` artifact.
- **GHCR visibility — chosen default: PUBLIC.** This repo is public and the
  images contain no secrets (all secrets arrive via the VPS `.env`), so
  public packages let the VPS pull without any credential or PAT rotation.
  After the first release push, confirm in each package's settings that
  visibility is Public and flip it there if GHCR created it private.
  **If the owner ever flips the packages to private**, the VPS then needs,
  server-side only (never in this repo):

  ```bash
  # Classic PAT with read:packages, created by the package owner,
  # stored in a password manager; paste at the prompt, never pass on the
  # command line or commit it.
  echo "$GHCR_READ_TOKEN" | docker login ghcr.io -u kosori --password-stdin
  docker compose ... pull   # re-login when the token is rotated/revoked
  ```

- **Trivy by digest, after push** (`aquasecurity/trivy-action`, pinned by
  full SHA `ed142fd0…` = v0.36.0 at implementation time), two scans per
  image:
  - Advisory: `HIGH,CRITICAL`, `ignore-unfixed: true`, exit-code 0, SARIF
    uploaded to the Security tab (categories `trivy-api` / `trivy-web`).
    HIGH findings live there; they do not block the release.
  - Blocking: `CRITICAL`, `ignore-unfixed: true`, exit-code 1, table format
    in the log. Only **fixable** CRITICALs block: unfixed findings are
    excluded by design (`ignore-unfixed`), so a first-run base-image
    CRITICAL with no published fix neither blocks nor appears in SARIF.
    That is a stated design choice, not a silent pass of a fixable finding.
  - **Exception process (no silent exit-0):** a blocking fixable CRITICAL
    fails the release job. Fix by bumping the affected base image/package
    in the Dockerfiles and re-tagging. Releasing over a fixable CRITICAL
    requires an owner decision recorded in a reviewed PR that changes the
    workflow knowingly — never add `continue-on-error` ad hoc. To audit
    unfixed findings manually, run Trivy locally without `ignore-unfixed`
    against the pushed digest.
- **Digest-pinned prod compose:** `infra/compose.prod.yaml` pins
  api/worker/worker-ai to `ghcr.io/kosori/nagame-api@sha256:<digest>` and
  web-init to the web digest, each with `build: !reset []` so `up` can
  never silently build local source. The committed digests are the obvious
  placeholder `REPLACE_WITH_RELEASE_DIGEST` until the first release: pulls
  deliberately fail until then. **Bumping a release = replace the four
  digest strings** with the new run's summary/artifact digests in a
  one-line PR to this file, merge, then on the VPS `docker compose ... pull`
  - `up -d` (same command as the prod boot above).
- **Web delivery (decided in #41): one-shot init container, not a baked
  web server.** `web-init` (prod profile only) runs the web image with its
  baked SPA emptied-then-copied into the shared `webdist` volume
  (replace-not-merge: stale assets from a previous digest cannot linger),
  and edge Caddy `depends_on` it with `service_completed_successfully`.
  Rationale: the existing topology (one edge Caddy serving `webdist` and
  proxying the API per `infra/Caddyfile`) stays byte-identical between dev
  and prod — a baked-Caddy web service would have forced a second
  Caddyfile/topology in prod. Dev flow is untouched: without this override
  `webdist` is still filled by copying a host-built `dist`. Fresh volume:
  web-init fills it before Caddy starts. Redeploy: new web-init empties
  and refills the volume; document navigations revalidate
  (`Cache-Control: no-cache` on doc requests), so clients pick up the new
  assets.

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
2. **Share app — separate Access application** on the shares hostname,
   scoped to BOTH paths `/s` AND `/s/*`: policy = Allow everyone. Slug
   secrecy + optional share password + rate limiting still apply in the
   app. Scoping matters: the bypass must cover bare `/s` and `/s/*` and
   nothing else. **Trap:** a single `/s/*` path rule does not match bare
   `/s` — guests hitting the bare path then get bounced to a login/loop.
   Add both path entries, then prove it with matrix row 5 below.
3. **Service tokens** for script/agent access: a per-device service token
   passes Access without a browser redirect, but only once it is _bound_
   — creating the token alone does nothing. Add an **Include → Service
   Token** rule to the main Access app's policy selecting that token.
   The nagame API token remains the real credential (double auth for
   extension/agent paths).

**Status: PREP DONE 2026-12-13, execution BLOCKED on owner setup** — the
checklist and matrix below are execution-ready (exact commands, real
routes only; there is no `/api/*` prefix). No tunnel token or Access
credentials were available, so nothing here has run against real
Cloudflare. Do not record the matrix as passed until it is executed and
the transcript section is filled in.

## Owner setup checklist (run in this exact order)

External inputs needed, in order (~30-45 min of dashboard work):

1. **Zone on Cloudflare DNS.** Add the domain to Cloudflare. If the
   registrar is elsewhere, delegate NS records to the two Cloudflare
   nameservers and wait until the zone shows **Active**.
2. **Zero Trust org.** Zero Trust -> Settings: enable Zero Trust and set
   the organization/team domain (e.g. `<team>.cloudflareaccess.com`).
   Matrix PASS criteria reference this host in redirect `Location`s.
3. **Remotely-managed tunnel.** Zero Trust -> Networks -> Tunnels ->
   Create tunnel (Cloudflared), name it (e.g. `nagame`). Copy the tunnel
   token — it goes into the VPS `.env` in step 8, never into this repo.
4. **Public hostnames on that one tunnel**, both -> `http://caddy:80`
   (dashboard tunnel routes; shape mirrors
   `infra/cloudflared-ingress.example.yaml`):
   - `nagame.<domain>` -> `http://caddy:80`
   - `shares.<domain>` -> `http://caddy:80`
   - catch-all/no-match keeps the default 404 behavior.
5. **Main Access app** on `nagame.<domain>`: policy = Owner identity only
   (your email and/or IdP group). This gates the app, `/auth/*`, and all
   media.
6. **Shares Access app** on `shares.<domain>`: add **two** path entries —
   `/s` and `/s/*` — policy = Allow everyone. Verify bare `/s` with
   matrix row 5 (the `/s/*`-only trap above).
7. **Service token + binding.** Zero Trust -> Access -> Service Tokens ->
   create one per device/operator; store Client ID + Secret in the
   password manager immediately. Then bind it: main Access app -> policy ->
   add rule **Include -> Service Token** = that token. Without the binding
   the token authenticates to nothing (matrix rows 2-3 fail with a
   redirect).
8. **Secrets onto the VPS / operator env.**
   - VPS repo-root `.env` (chmod 600): `CLOUDFLARE_TUNNEL_TOKEN=<tunnel token>`
     (see `.env.example`). Nothing else Cloudflare goes here.
   - Service-token Client ID/Secret: password manager + operator shell
     env only (`CF_ACCESS_CLIENT_ID` / `CF_ACCESS_CLIENT_SECRET` below).
     The app never reads them; they are not app config and must not land
     in `infra/compose.prod.yaml` or any committed file.
9. **Release digests, then prod boot.** Replace the four
   `REPLACE_WITH_RELEASE_DIGEST` placeholders in
   `infra/compose.prod.yaml` (api, worker, worker-ai, web-init) with the
   digests from a #41 release run — one-line PR, merge, then on the VPS:

   ```bash
   docker compose --env-file .env -f infra/compose.yaml \
     -f infra/compose.prod.yaml --profile prod pull
   docker compose --env-file .env -f infra/compose.yaml \
     -f infra/compose.prod.yaml --profile prod up -d
   # worker-ai wanted? add: --profile ai  (both --profile flags together)
   ```

   Local render of this exact command shape was re-verified 2026-12-13
   (prep): `config` exits 0, services = db/web-init/worker/api/caddy/
   cloudflared (worker-ai joins with `--profile ai`), **zero published
   ports**. Pulls fail until the digest placeholders are replaced — that
   is deliberate (see #41 section above).
10. **Execute the matrix below** and fill the transcript template. Any
    FAIL: file a follow-up ticket and hold the exposure claim/tag until
    fixed (ticket #45 acceptance).

## Curl verification matrix (requires real CF/Access)

Set these in the operator shell first (values from the checklist;
`NAGAME_API_TOKEN` is a read-scoped nagame API token, `ITEM_ID` an item
with an original, `SHARE_SLUG` a valid share slug):

```bash
export MAIN_HOST=nagame.example.com          # nagame.<domain>
export SHARES_HOST=shares.example.com        # shares.<domain>
export CF_ACCESS_CLIENT_ID=...               # service token (manager only)
export CF_ACCESS_CLIENT_SECRET=...
export NAGAME_API_TOKEN=...                  # read-scoped nagame Bearer
export ITEM_ID=...                           # item with an original
export SHARE_SLUG=...                        # valid share slug
# Sanity: never paste -v output into the transcript (it echoes
# Authorization / CF-Access-* request headers). Use the forms below.
```

| #   | Purpose                                                               | Command                                                                                                                                                                                                                                                                                                                        | Expected status / headers                                                                                                                                                                                                                                               | PASS criteria                                                                                                                                                                                                                                                                                                                      |
| --- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0   | No published origin ports on the VPS (host check, not curl)           | `ss -tlnp \| grep -E ':(80\|8000\|8080)\b'` on the VPS, plus `docker compose --env-file .env -f infra/compose.yaml -f infra/compose.prod.yaml --profile prod config \| grep -c published:`                                                                                                                                     | No listen lines for app ports; grep count `0`                                                                                                                                                                                                                           | PASS: no origin port published; count 0. FAIL: any nagame port listening publicly                                                                                                                                                                                                                                                  |
| 1   | No credentials -> Access gates the app (`/auth/me`, real route)       | `curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://$MAIN_HOST/auth/me`                                                                                                                                                                                                                                         | `302` with `redirect_url` on `https://<team>.cloudflareaccess.com/cdn-cgi/access/login/...`                                                                                                                                                                             | PASS: 302 to Access login. FAIL: 401 (reached the app — Access not gating) or 200                                                                                                                                                                                                                                                  |
| 2   | Service token alone passes Access (SPA shell)                         | `curl -sS -o /dev/null -w '%{http_code}\n' -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" https://$MAIN_HOST/`                                                                                                                                                          | `200`, `content-type: text/html` (Caddy/webdist); no redirect                                                                                                                                                                                                           | PASS: 200, empty redirect_url. FAIL: 302 (token not bound — checklist step 7)                                                                                                                                                                                                                                                      |
| 3   | Service token + nagame Bearer -> app identity (`/auth/me`)            | `curl -sS -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" -H "Authorization: Bearer $NAGAME_API_TOKEN" https://$MAIN_HOST/auth/me`                                                                                                                                       | `200` JSON `{"id":...,"username":...,"auth_kind":"token","scope":"read"}`                                                                                                                                                                                               | PASS: 200 + username present, no token material in body. FAIL: 302 (Access) or 401 (app token rejected)                                                                                                                                                                                                                            |
| 4   | Shares bypass on `/s/<slug>` (no credentials)                         | `curl -sS -o /dev/null -D - https://$SHARES_HOST/s/$SHARE_SLUG \| grep -iE '^(HTTP/\|referrer-policy\|location)'`                                                                                                                                                                                                              | App response with `Referrer-Policy: no-referrer` and **no** `location:` to Access — 200 for a valid slug once the `/s/*` API routes exist (today the app has no `/s` route yet, so 404 from the API is the correct pre-shares result; the bypass behavior is identical) | PASS: reaches the app, no Access redirect. FAIL: 302 to cloudflareaccess (bypass app missing/mis-scoped)                                                                                                                                                                                                                           |
| 5   | Bare `/s` bypass (no credentials) — catches the `/s/*`-only trap      | `curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://$SHARES_HOST/s`                                                                                                                                                                                                                                             | App response, **not** an Access redirect (404: the app has no bare-`/s` route, Caddy proxies it to the API); no redirect loop                                                                                                                                           | PASS: redirect_url empty / non-Access and code is the app's (404). FAIL: 302 to cloudflareaccess.com or a loop — add the bare `/s` path entry (step 6)                                                                                                                                                                             |
| 6   | Bypass does not leak to non-`/s` paths on the shares host             | `curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://$SHARES_HOST/auth/me`                                                                                                                                                                                                                                       | `302` to Access login **or** `401` from the app (`{"detail":"unauthenticated"}`) if the path passes through ungated — either way never an authenticated 200                                                                                                             | PASS: status in {302, 401} with no identity body. FAIL: 200                                                                                                                                                                                                                                                                        |
| 7   | Range request through the full stack -> 206                           | `curl -sS -o /dev/null -D - -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" -H "Authorization: Bearer $NAGAME_API_TOKEN" -H 'Range: bytes=0-1023' https://$MAIN_HOST/media/items/$ITEM_ID/original \| grep -iE '^(HTTP/\|content-range\|accept-ranges\|content-length)'` | `206`, `Content-Range: bytes 0-1023/<total>`, `Accept-Ranges: bytes`, `Content-Length: 1024`                                                                                                                                                                            | PASS: all four headers as shown. FAIL: 200 (range ignored), 302 (Access), or 401 (app auth)                                                                                                                                                                                                                                        |
| 8   | Spoofed `Cf-Access-*` headers never become app identity (strip proof) | `curl -sS -w '\n%{http_code}\n' -H 'Cf-Access-Authenticated-User-Email: owner@example.com' -H 'Cf-Access-Jwt-Assertion: spoofed' https://$SHARES_HOST/auth/me` (shares host = no Access in the way, so only the strip + app auth stand between the spoof and identity)                                                         | `401` `{"detail":"unauthenticated"}` despite the spoofed identity headers                                                                                                                                                                                               | PASS: 401 unauthenticated. The API never reads or logs `Cf-Access-*` headers, so behavioral proof is exactly this 401 plus the strip itself: Caddy removes all six headers (`request_header -Cf-Access-*` in `infra/Caddyfile`, #19) and the #19/O1B scratch proof showed them absent at the API. FAIL: 200 or any identity echoed |
| 9   | `/docs` stays off in prod (behind Access)                             | `curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" https://$MAIN_HOST/docs`                                                                                                                                      | `404` from the app, no Access redirect                                                                                                                                                                                                                                  | PASS: 404. FAIL: 200 (docs exposed) or 302 (token unbound)                                                                                                                                                                                                                                                                         |

## Execution transcript (fill in at run time — currently empty)

Redaction rules for every entry: record **status codes, `Location`
host/path prefix, `Content-Range`, and PASS/FAIL only**. Never record:
CF Access JWTs, the `CF_Authorization` cookie, service-token Client
ID/Secret, the nagame Bearer token, session cookies, or the tunnel
token. Do not paste `curl -v` output (it prints request credential
headers); the matrix commands above are already redaction-safe.

| #   | Date/time (UTC) | Host | Status | Key headers (redacted) | Result      | Notes                |
| --- | --------------- | ---- | ------ | ---------------------- | ----------- | -------------------- |
| 0   |                 | VPS  |        | published-port count:  | PASS / FAIL |                      |
| 1   |                 |      |        | Location host:         | PASS / FAIL |                      |
| 2   |                 |      |        |                        | PASS / FAIL |                      |
| 3   |                 |      |        | username present:      | PASS / FAIL |                      |
| 4   |                 |      |        | Referrer-Policy:       | PASS / FAIL |                      |
| 5   |                 |      |        | redirect_url:          | PASS / FAIL | bare-`/s` trap check |
| 6   |                 |      |        |                        | PASS / FAIL |                      |
| 7   |                 |      |        | Content-Range:         | PASS / FAIL |                      |
| 8   |                 |      |        |                        | PASS / FAIL | spoof strip proof    |
| 9   |                 |      |        |                        | PASS / FAIL |                      |

Executed by: <name> · Env: <MAIN_HOST / SHARES_HOST> · Tunnel:
remotely-managed · Overall: ALL PASS / FAILURES FILED AS <ticket>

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
