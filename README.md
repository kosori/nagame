# nagame

Self-hosted visual DAM / reference library. See `GLOSSARY.md` for domain
language and `docs/adr/` for decisions.

## Stack

- `apps/web` — Vite + React 19 + TypeScript (strict) + TanStack Router
  (file-based) + TanStack Query 5 + Tailwind 4 + shadcn/ui vendored per-app
  (`base-nova`, Tabler icons).
- `apps/api` — FastAPI + Pydantic v2 + SQLAlchemy 2 (sync + psycopg3) /
  Alembic via uv, src layout. Service layer is the primary test seam
  (real Postgres + temp library filesystem fixtures in
  `apps/api/tests/conftest.py`).
- `packages/api-client` — TypeScript client generated from the FastAPI
  OpenAPI document by `@hey-api/openapi-ts`; committed, drift-gated in CI.
- `infra/` — Compose topology, Dockerfiles, Caddyfiles.
- Toolchain pins live in `mise.toml` (Node 26, Bun, uv). Python is owned by
  uv (`apps/api/.python-version`, currently 3.13 — ticket #3's Phase-0
  gate passed the full RapidOCR stack on 3.13; see
  `docs/evidence-phase0.md`). Turbo requires a `devEngines.packageManager`
  declaration to discover Bun workspaces, so root `package.json` mirrors the
  Bun version there; `scripts/check-pins.sh` (in `mise run check` and CI)
  fails if it drifts from `mise.toml`.

## Capacity

- **25k items** on the current disk iff average file size ≤ ~3.5 MB
  (originals + derivatives beside them).
- **100k items** only with ≥ 400 GB `LIBRARY_PATH` volume.
- The **50k p95** figure (`docs/evidence-v1-exit.md`) is a latency
  gate (facets/pagination p95 < 300 ms), not a capacity claim.
- Disk alerts: warn ≥ 75% used, critical ≥ 85% (writes refused);
  see `docs/ops/production-exposure.md`.

## Dev

```bash
mise install
bun install --frozen-lockfile
(cd apps/api && uv sync --frozen)
cp .env.example .env
(cd apps/api && uv run nagame import --dry-run /path/to/tree)  # pure plan, no writes
(cd apps/api && uv run nagame import /path/to/tree)            # lossless import
(cd apps/api && uv run nagame rebuild-index)                   # projection from files only
(cd apps/api && uv run nagame verify --repair)                 # drift check / repair
mise run dev     # Vite + uvicorn + light worker (native processes)
mise run check   # ordered gates: pins, API drift, lint, types, tests
mise run gen-api # regenerate openapi.json + TS client (no DB needed)
mise run migrate # alembic upgrade head
```

Preview generation (light worker, capped child per Item) shells out to
`ffmpeg`/`ffprobe` (video poster/sprite, JPEG XL stills) and `pdftoppm`
(PDF page 1) — install both on dev hosts (`apt install ffmpeg
poppler-utils`); the API/worker image already carries them. Derivatives
(`thumb{128,256,512,1024}.webp`, `preview.webp`/`poster.webp` + `sprite.webp`,
`sanitized.svg`, `preview.json` with ThumbHash/palette/phash) live beside
`original.<ext>` in the per-Item dir; presence = file exists.

## Compose smoke

```bash
mise run compose-up   # db + api + worker + caddy (worker-ai: --profile ai)
curl localhost:8080/healthz
curl localhost:8080/readyz
mise run compose-down
```

Services publish no host ports except Caddy (`8080:80`). The edge Caddyfile
is the entrypoint: per-prefix handles proxy to the api (`/healthz`,
`/readyz`, `/diskz`, `/media/*`, `/auth/*`, `/search*`, `/smart-folders*`,
`/folders*`, `/jobs/*`, `/imports*`, `/tags*`, `/s`, `/s/*`), while
`@apiJson`/`@trashApi` proxy only non-document fetches (no `text/html`
Accept) for the shared SPA/API paths `/items/{id}` and `/trash*`, and
`@itemsAction` always proxies `/items/bulk` and
`/items/{id}/(trash|restore|original)`. Everything else serves the SPA
from the `webdist` volume with client-side-routing fallback. In prod the
one-shot `web-init` (see `infra/compose.prod.yaml`) empties and refills
that volume from the digest-pinned web image before Caddy starts; the
standalone web image (`infra/Dockerfile.web`) also serves the SPA by itself.
Cloudflared runs only under `--profile tunnel` and needs
`CLOUDFLARE_TUNNEL_TOKEN` in `.env`; tunnel ingress points at
`http://caddy:80`.

Fresh `library`/`issues` named volumes inherit uid 10001 from the api
image. If a volume was created root-owned, fix once with:

```bash
docker run --rm -v nagame_library:/v -v nagame_issues:/i alpine \
  chown -R 10001:10001 /v /i
```

## Testing

- Python: service-layer tests against real Postgres + temp library
  filesystem (`apps/api/tests/`). DB fixtures skip when
  `TEST_DATABASE_URL`/`DATABASE_URL` is unset; CI provides a pgvector
  service container.
- Web: Vitest stubs (`apps/web/src/**/*.test.tsx`). Playwright smoke
  exists (`apps/web/e2e/golden-paths.spec.ts`): the 3 golden paths as
  the secondary seam — run `mise run e2e` locally (needs disposable
  `DATABASE_URL`) or via the CI smoke job.
