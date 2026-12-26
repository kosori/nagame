# v1.1 dual-theme audit evidence (#66)

Proves the redesign rather than promising it: theme drift is guarded by
test, every shipped surface was checked in both OS schemes at the three
target widths, the scroll bench was re-recorded, and the docs point at the
shipped token system.

- Host: Linux aarch64, 2 cores, 11 GiB RAM (shared VPS).
- Branch: `codingcodax/66-audit` off `origin/codingcodax/v1.1-integration`
  (`aeeab144 merge: #63 trash query UI`).
- Stack: real API + Postgres (`pgvector/pgvector:0.8.7-pg17`) + production
  `vite preview` build; real ingest uploads for every fixture.

## 1. Automated theme guard

`apps/web/src/styles/theme-literals.test.ts` runs in the normal
`bun run test` path (and therefore `mise run check`). It scans
`apps/web/src/**/*.{ts,tsx,css}` minus `*.test.*` and fails on:

- raw colour literals: `#rgb`/`#rrggbb`/`#rrggbbaa`, `rgb()`, `rgba()`,
  `hsl()`, `hsla()`;
- hardcoded Tailwind palette utilities (`bg-white`, `bg-black`,
  `text-white`, `text-black`, `border-white`, `shadow-black`, plus every
  `slate|gray|neutral|zinc|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose`
  shade, with opacity modifiers, across `bg|text|border|ring|fill|stroke|
  from|via|to|divide|outline|placeholder|shadow|decoration|accent|caret`).

Exemptions are intentionally small and documented in the test:

- `src/styles/tokens.css` — the palette source of truth;
- `src/lib/thumbhash.ts` — its `rgb()` is the decoded average colour of an
  artifact (data, not a palette choice).

The test carries its own positive/negative samples, so the scanner cannot
silently stop matching. Real-tree self-sample: a throwaway
`src/lib/__guard_probe.ts` with `bg-white text-black border-slate-200
shadow-black` plus a `#fff` literal failed the suite with all five
offenders reported at their line/column; removing the file returned the
suite to green.

`src/styles/tokens.test.ts` still pins both palettes, the 10/8/12/pill
radius scale, `color-scheme`, every custom property's theme mapping and
the documented WCAG AA contrast pairs. No unmapped tokens were found, so
the drift test needed no extension (`37/37` style tests green: 26 token +
7 theme + 4 literal).

## 2. Browser matrix (`e2e/theme.spec.ts`)

Each state is exercised in `light` and `dark` via
`page.emulateMedia({ colorScheme })` with computed-style assertions (no
screenshots): body background/foreground and `color-scheme` equal the
token table, topbar/sidebar/popover/dialog/stage panels read their role
tokens, the document carries no `.dark`/`.light` class, and no inline
script exists. The library test reloads under dark and asserts the
palette persists. Surface states that cannot be reached on a seeded
library (loading, error, empty library, empty folder) are driven by a
`page.route` on `/search**` while the real shell stays mounted.

| State                                                            | 1440       | 1100       | 390        |
| ---------------------------------------------------------------- | ---------- | ---------- | ---------- |
| Library (tiles, topbar, sidebar/rail/drawer, reload persistence) | light/dark | light/dark | light/dark |
| 404                                                              | light/dark | light/dark | light/dark |
| Offline strip                                                    | light/dark | light/dark | light/dark |
| Library Sort/Filter popovers and Import dialog                   | light/dark | light/dark | light/dark |
| Library loading, error, empty library, empty folder, no matches  | light/dark | light/dark | light/dark |
| Library docked inspector (empty)                                 | light/dark | —          | —          |
| Detail, QuickLook, Jobs, Import page                             | light/dark | light/dark | light/dark |
| Trash query chrome (Sort/Filter popovers)                        | light/dark | light/dark | light/dark |
| Trash no-matches                                                 | light/dark | light/dark | light/dark |
| Trash inspector (docked/sheet/bottom sheet)                      | light/dark | light/dark | light/dark |
| Empty trash dialog                                               | light/dark | light/dark | light/dark |
| Trash empty state                                                | light/dark | light/dark | light/dark |
| Login card (unauthenticated context)                             | light/dark | light/dark | light/dark |

Full e2e run (all specs, `scripts/e2e-smoke.sh` against a truncated
disposable Postgres): **34 passed (3.1 m)**, including the 16-test theme
matrix and the existing golden paths, inspector, import, mobile-shell,
jump-to-date, trash and library-state specs.

## 3. Scroll bench (re-recorded)

Harness: `apps/web/bench/scroll-bench.mjs` (dependency-free CDP driver,
rAF frame-gap collection), production `vite preview` build at
1440×900, headless Chromium, 45 s cap, densities 96/180/320 with
captions on and off. Host load average is recorded per run in the JSON
samples; the 2-core VPS stayed between 1.6 and 10.6 during the passes.

Corpus: **10,116 Items** — 10,000 deterministic 1×1 decodable PNGs with
unique RGB imported through the real `POST /imports/zip` (1.7 MB stored
zip, 3 m 26 s ingest) plus the 116 e2e fixture Items (10,114 live, 2
trashed). **10k caveat:** the full decoded corpus was unavailable.
Preview generation runs at roughly 0.6 Item/s for these tiny files on
this host (multi-worker included), so the worker was stopped before
measuring rather than letting CPU contention distort the frames. At
measurement **451 of 10,000** benchmark Items had preview derivatives;
the other 9,549 were `pending` with no ThumbHash, so their tiles rendered
the `--muted` placeholder box and their derivative requests returned 404
(9,170 media 404s and **0 media 200s** in the API log during the passes).
The 451 previewed Items are the oldest (bench-00000–00451) and therefore
the tail of newest-first scrolling, so the passes barely reached their
derivatives. This matches the v1.0 10k baseline caveat ("preview
derivatives were never generated"), so the numbers measure layout,
virtualization and network cost, not image decode. Every one of the
10,114 live tiles was rendered during a pass (a DOM probe over a full
pass saw 10,114 distinct tile ids), and every pass ended at the bottom of
the scroller (`scrolledTo + clientHeight = scrollHeight`).

| Density | Captions | Seconds | Median frame | Mean FPS | p95 frame | Max frame | Long >50 ms | Loadavg |
| ------- | -------- | ------- | ------------ | -------- | --------- | --------- | ----------- | ------- |
| 96      | on       | 37.56   | 16.7 ms      | 44.7     | 50.0 ms   | 350.0 ms  | 51          | 1.59    |
| 180     | on       | 43.26   | 16.7 ms      | 47.8     | 33.4 ms   | 283.3 ms  | 38          | 7.70    |
| 320     | on       | 45.00   | 16.7 ms      | 49.1     | 33.4 ms   | 200.0 ms  | 39          | 8.38    |
| 96      | off      | 36.64   | 16.7 ms      | 47.1     | 50.0 ms   | 216.6 ms  | 54          | 4.94    |
| 180     | off      | 38.52   | 16.7 ms      | 50.1     | 33.4 ms   | 250.0 ms  | 22          | 8.18    |
| 320     | off      | 45.01   | 16.7 ms      | 52.7     | 33.3 ms   | 333.3 ms  | 16          | 10.61   |

Reading: the median frame is vsync-clean (16.7 ms ≈ 60 fps) at every
density with captions on or off, so the caption band (#58) adds layout
height but no per-frame regression. Against the recorded v1.0 10k
production-build baseline (`docs/evidence-v1-exit.md`, p95 **83.3 / 50.0
/ 50.0 ms** and long-frame share **11.2 / 4.9 / 3.4 %** at 96/180/320) the
re-record is no worse at every density: p95 50.0/33.4/33.4 and long-frame
share 3.0/1.8/1.8 % with captions on, 50.0/33.4/33.3 and 3.1/1.1/0.7 %
off. The earlier dev-server baseline there was worse still (p95
267/150/83, long 144/241/156). This is directional, not like-for-like:
the v1.0 run used a mixed corpus and 30 s passes, this one a uniform 10k
PNG corpus and 37–45 s passes. Raw samples:
`docs/evidence-v1.1-theme-audit/scroll-*.json`.

## 4. Documentation

- `apps/web/README.md` describes the shipped dual theme, the radius scale,
  the CSS-only activation, the manifest limitation, and now the guard.
- `apps/web/src/styles/tokens.css` header documents the one palette source
  and the guard exemption.
- `docs/design/README.md` records that the design-worktree spec is
  superseded by issue #53, ADRs 0007–0009 and the shipped token system.
