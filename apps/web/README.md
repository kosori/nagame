# nagame web shell

Vite + React 19 + TanStack Router (file-based) + TanStack Query + Tailwind 4.
Read path in ticket #11: login gate, URL-param search, facet chips with live
counts, justified virtualized gallery. All UI strings live in
`src/lib/en.ts` (typed, English-only in v1).

## Routes

| Path                 | What                                                                                                                                                                      |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/login`             | Owner-session login (`POST /auth/login`); already-signed-in users redirect onward                                                                                         |
| `/`                  | Library gallery. Search state in URL params: `q`, `tags` (comma-separated), `type`, `folder`, `after`, `sort`, `view`. Density/scroll are excluded from the URL by design |
| `/folders/$folderId` | Redirects to `/?folder=<id>` (subtree scope)                                                                                                                              |
| `/items/$itemId`     | Detail: large preview + editable inspector (#12)                                                                                                                          |
| `/import`            | Web upload import: per-file progress + failure list (#15)                                                                                                                 |
| `/jobs`              | Lane state chips + per-Item AI state deep link (`?item=<id>`) (#15)                                                                                                       |
| anything else        | 404 (`__root` not-found)                                                                                                                                                  |

Protected routes bootstrap the session with `GET /auth/me` in `beforeLoad`
and redirect to `/login?redirect=<here>` when unauthenticated.

## Semantic tokens (light + dark)

The approved v1.1 redesign ships both themes from **one semantic token
set** (`src/styles/tokens.css`, guarded by `src/styles/tokens.test.ts` and
`src/styles/theme.test.ts`). Light is the base on `:root`; dark is the same
roles with flipped values. Components read roles only — `bg-background`,
`bg-card`, `bg-muted`, `bg-muted-strong`, `text-foreground`, `text-body`,
`text-muted-foreground`, `border-border`, `bg-accent`,
`text-accent-foreground`, `bg-primary`, `text-primary-foreground`,
`text-destructive`, `text-success`, `text-warning` — and never branch on
the theme.

| Token                      | Light                   | Dark                  | Role                                                           |
| -------------------------- | ----------------------- | --------------------- | -------------------------------------------------------------- |
| `--background`             | `#FFFFFF`               | `#020617`             | App canvas                                                     |
| `--card`, `--popover`      | `#FFFFFF`               | `#0F172A`             | Panels, popovers, stat cards                                   |
| `--muted`, `--secondary`   | `#F8FAFC`               | `#0F172A`             | Sidebar/topbar/input/chip fills                                |
| `--muted-strong`           | `#F1F5F9`               | `#1E293B`             | Tracks, active rows, pressed fills                             |
| `--border`, `--input`      | `#E2E8F0`               | `#1E293B`             | Hairline borders and input strokes                             |
| `--primary`, `--ring`      | `#2563EB`               | `#60A5FA`             | Brand blue, focus ring                                         |
| `--primary-foreground`     | `#FFFFFF`               | `#0F172A`             | Text on primary                                                |
| `--accent` / `-foreground` | `#EFF6FF` / `#1E40AF`   | `#172554` / `#BFDBFE` | Active nav row, selected fills                                 |
| `--foreground`             | `#0F172A`               | `#F1F5F9`             | Titles and primary text                                        |
| `--body`                   | `#334155`               | `#CBD5E1`             | Body copy and tile captions                                    |
| `--muted-foreground`       | `#64748B`               | `#94A3B8`             | Meta text (AA at 11px; never on `--muted-strong`)              |
| `--destructive`            | `#DC2626`               | `#EF4444`             | Errors, trash, purge                                           |
| `--success`, `--warning`   | `#16A34A`/`#D97706`     | same                  | Status fills/dots only — not AA as body text on light          |
| `--stage`                  | `#F1F5F9`               | `#020617`             | Detail/QuickLook backdrop                                      |
| `--scrim`                  | `rgba(15,23,42,.40)`    | `rgba(2,6,23,.72)`    | Modal/sheet backdrop                                           |
| `--badge-scrim`            | `rgba(255,255,255,.78)` | `rgba(2,6,23,.62)`    | Badge pill over artwork                                        |
| `--logo-back`              | `#60A5FA`               | `#BFDBFE`             | Brand mark back rectangle (the one logo-specific literal pair) |

Radius scale: tile `10px`, inner/control `8px`, panel `12px`, chips are
pills (`9999px`). `--radius` stays the control radius, so upstream
`rounded-lg` lands on controls and `rounded-xl` on panels.

Theme activation is **CSS only** (decision: ADR 0008): `:root` holds the
light palette, `@media (prefers-color-scheme: dark)` overrides it under
`:root:not(.light)`, and a `.dark` block stays as the future explicit
override hook. No inline script, no runtime class watcher, no
`documentElement` mutation — production ships a CSP without inline
scripts and CSS alone prevents a white flash. `color-scheme` is declared
in `tokens.css` only, so native date inputs, sliders, scrollbars and form
controls follow the theme. There is **no in-app theme toggle**.

`index.html` carries two media-scoped `theme-color` metas (light
`#FFFFFF`, dark `#020617`) so the browser chrome matches the active
ground. `public/manifest.webmanifest` is static: it keeps the light-first
values (`background_color: #FFFFFF`, `theme_color: #2563EB`) and cannot follow the OS — only the runtime metas adapt.

Contrast is enforced by test, not prose: `tokens.test.ts` computes WCAG
2.1 ratios for the documented body/meta/primary/accent/destructive pairs
in both themes. Focus rings remain the global 2px `--ring` outline
(`:focus-visible`), and `prefers-reduced-motion` disables transitions and
animations globally.

Drift is enforced too: `styles/theme-literals.test.ts` fails on raw
hex/rgb/hsl literals and hardcoded Tailwind palette utilities (`bg-white`,
`text-black`, `slate-*`, `neutral-*`, `zinc-*`, `shadow-black`, …) in UI
source. `tokens.css` is the palette source of truth and is excluded; the
only allow-listed file is `lib/thumbhash.ts`, whose `rgb()` is the decoded
average colour of an artifact rather than a design choice. Browser proof
of the dual theme (palette flips, reload persistence, no inline theme
script, every state at 1440/1100/390) lives in `e2e/theme.spec.ts` and is
recorded in `docs/evidence-v1.1-theme-audit.md`.

## Justified gallery + anchor strategy

`src/lib/justified.ts` is a pure row-packing function: aspect ratios →
row heights from container width (full rows span the width exactly; the
last row keeps the target height). Rows render through a 1-D TanStack
Virtual virtualizer — deliberately **not** masonry `lanes`. Tiles are
aspect-ratio boxes with ThumbHash placeholders (no layout shift) and
lazy derivative loading (`/media/items/{id}/{thumb128|thumb256|thumb512|thumb1024}`,
chosen by density tier).

Density (slider) and container resize repack rows. The anchor is the
first Item of the row at the viewport top **by Item id**, plus the pixel
offset inside that row (`anchorAt` before the repack,
`scrollTopForAnchor` after), so the same Item stays at the top.
Keyboard: roving tabindex with arrow/Home/End/Page movement
(`moveFocus`), Enter opens the Item, `/` focuses search.

## Media endpoints (backend, #11)

`GET /media/items/{item_id}/{derivative}` — read-scope (session cookie
or `read` Bearer), derivatives `thumb128/256/512/1024`, `preview`, `poster`,
`sprite`, `svg` (sanitized). Responses: `Cache-Control: private,
max-age=31536000, immutable` (content addressed by SHA-256),
`X-Content-Type-Options: nosniff`, ETag with the hash; SVG additionally
serves the CSP sandbox and is only loaded via `<img>`. The Item
original download is ticket #12 and is not served here.

Also added for the read path: `GET /items/{id}` (single Item) and
`GET /folders` (jump-to-Folder list), both read-scope.

## Dev / prod routing

Vite (`apps/web/vite.config.ts`) and Caddy (`infra/Caddyfile`) proxy the
same-origin API prefixes (`/auth`, `/search`, `/smart-folders`,
`/folders`, `/media`) to the API. `/items/{id}` is shared between the
SPA page route and the JSON API: only `Accept: application/json`
fetches proxy to the API; document navigations serve the SPA shell.

## PWA shell, required states & smoke (#15)

Hand-rolled service worker (`public/sw.js`, ~80 lines) instead of
vite-plugin-pwa/workbox: the shell-only policy is small enough to
audit directly, and no generator dependency is needed to precache
hashed bundles — a 30-line Vite plugin (`closeBundle` in
`vite.config.ts`) injects the dist precache list + denylist into SW
marker blocks from `src/lib/sw-rules.ts` (single source of truth,
drift-pinned by `sw-rules.test.ts`). Rules: precache app shell only
(index, hashed JS/CSS, manifest, icons); `/api/`, `/media/`,
`/auth/`, `/search`, `/jobs`, `/imports`, `/trash`, `/smart-folders`,
`/folders`, `/tags`, `/items/`, health probes and `/s/` are NEVER
cached or intercepted; navigations are network-first with the cached
`/index.html` as offline fallback; static assets cache-first with
background revalidation. Updates never auto-apply: a waiting SW
prompts (`PwaUpdatePrompt`), and applying waits for the import-page
batch tracker (`import-activity.ts`) to go idle — never mid-import.

Required-states catalogue: empty-library / empty-folder /
zero-results / empty-trash were already distinct (#11/#13). Added in
#15: first-run no-Owner CLI guidance (`GET /auth/setup-status`
read-only probe → login page card, never a web setup form); web
import page (`/import`: per-file XHR progress + per-file failure
list from the imports API); jobs view (`/jobs`: queued / running /
paused / failed / done chips + derived `partial` per lane from
`/jobs/status`, polling only while active; per-Item AI-state chips
via `/jobs?item=<id>`, linked from detail); offline shell banner.

Playwright smoke: exactly 3 golden paths (`e2e/golden-paths.spec.ts`,
chromium only) against real API + Postgres + temp library —
entry point `mise run e2e` (needs disposable `DATABASE_URL`;
`scripts/e2e-smoke.sh` migrates, truncates, creates the Owner via
the CLI, builds, serves API + `vite preview`, runs specs; no worker,
so preview jobs stay queued for golden path 3). CI job `smoke`
(x86, needs `test`) mirrors it.

Manual verification notes (automation can't reach these):
first-run card needs a DB with no Owner (fresh compose volume);
offline reload needs the production build served over HTTPS/localhost
with DevTools offline toggle after first load; the update prompt
needs a rebuilt SW deployed against an already-controlled page —
start an import on `/import` while accepting the update to confirm
the reload defers until the batch finishes.
