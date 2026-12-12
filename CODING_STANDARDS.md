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
  deliberately per-module later. SQLAlchemy is sync (psycopg3) in the
  skeleton; async is a later service-layer decision.
- Tests: service layer is the primary seam (real Postgres + temp library
  filesystem, never sqlite); browser smoke stays thin (Playwright later).
- Python version: 3.12 until ticket #3's Phase-0 OCR gate decides on 3.13;
  flip `requires-python`, `.python-version`, Dockerfile base, and Ruff/Pyright
  targets together.
