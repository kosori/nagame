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

## Token translation (Doop frames → semantic tokens)

The Doop Hybrid++ frames are visual intent only (frame literals: blue
`#2f6fed`, radii tiles 3px / inner 4px / controls 5px / panels 6px /
chips 12px, light base, counts everywhere). Canvas tokens are _not_
copied. The vendored shadcn/ui `base-nova` theme is the base; every
divergence is deliberate (also documented in `src/styles/tokens.css`,
guarded by `src/styles/tokens.test.ts`):

| Token                   | Upstream base-nova                                     | Here                                          | Why                                                                                                                    |
| ----------------------- | ------------------------------------------------------ | --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `--radius`              | `0.625rem` (10px)                                      | `5px` (`--radius-control`)                    | Frame control radius                                                                                                   |
| `--radius-sm/md/lg/xl`  | derived from `--radius`                                | tile/inner/control/panel scale                | Frame radius scale as theme tokens (`rounded-tile` … `rounded-chip`); upstream `rounded-lg/xl` land on controls/panels |
| `--primary`, `--ring`   | upstream blue / neutral                                | `oklch(0.574 0.202 262)`                      | Frame `#2f6fed` converted to oklch                                                                                     |
| `--muted-foreground`    | `oklch(0.556 0 0)`                                     | `oklch(0.44 0 0)`                             | Frame greys (~3.2–3.5:1) fail WCAG AA; this passes at small sizes                                                      |
| `--stage`               | —                                                      | `oklch(0.965 0.005 262)`                      | Detail-view backdrop token (spec)                                                                                      |
| `--text-meta`           | —                                                      | `11px`                                        | Minimum text size gate (no text below 11px)                                                                            |
| button/input focus ring | upstream `focus-visible:ring-3`, `aria-invalid:ring-3` | `focus-visible:ring-2`, `aria-invalid:ring-2` | Frame 2px focus rings (also tabled in `tokens.css`; guarded by `tokens.test.ts`)                                       |

Unchanged from upstream: all neutral surfaces/foregrounds/borders.
Light theme only in v1 (`.dark` token values remain dark-ready but the
app never applies the `dark` class). New code must use semantic tokens
and the named radius scale — no per-component arbitrary radii/colors.
Vendored upstream exceptions: `button.tsx` xs/sm sizes use
`rounded-[min(var(--radius-md),10px)]` from upstream; left as-is.

Focus rings are a global 2px `--ring` outline (`:focus-visible`), and
`prefers-reduced-motion` disables transitions/animations globally.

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
