# Coding standards (stub)

- Conventional Commits; branches prefixed `codingcodax/`.
- Tool versions: `mise.toml` is the pin source (`scripts/check-pins.sh`
  guards the Turbo-required `devEngines` bun mirror). No top-level
  `packageManager` field anywhere.
- JS/TS: Biome + Ultracite (`bun run check` / `fix`). Tabs, single quotes.
  Root `overrides` pin `cross-spawn`/`js-yaml` past audit advisories in
  dev-tooling transitives so `bun audit` stays a green CI gate.
  Generated code is committed but lint-excluded (`routeTree.gen.ts`,
  `packages/api-client/src/**`).
- Python: Ruff (check + format) and Pyright in `standard` mode — `strict`
  proved noisy on skeleton stubs (unknown TestClient types); tighten
  deliberately per-module later. SQLAlchemy is sync + psycopg3 (settled;
  no async variant).
- Tests: service layer is the primary seam (real Postgres + temp library
  filesystem, never sqlite); browser smoke is the secondary seam — thin
  Playwright only: the 3 golden paths (`apps/web/e2e/golden-paths.spec.ts`)
  plus the v1.1 state/theme/trash/mobile/gallery browser specs (`mise run
  e2e` / CI smoke job).
- Python version: 3.13 (ticket #3 Phase-0 gate: RapidOCR stack passes on
  CPython 3.13.18/aarch64; see `docs/evidence-phase0.md`). Flip
  `requires-python`, `.python-version`, Dockerfile base, and Ruff/Pyright
  targets together if it ever moves.
