# v1.0 exit evidence audit — results (ticket #16)

Measured 2026-12-13 on the target host class: Linux aarch64
(7.0.0-1017-oracle), 2 cores, 11 GiB RAM — this VPS. **Contention warning:**
the host is shared (ticket #15 implementer active in parallel); load average
sat at **3–9 on 2 cores during the measurements below** (recorded per run).
Latency numbers are therefore contended upper bounds. Steady-state medians
are the trustworthy figures; first-run-after-generation outliers are called
out where they occurred.

Harnesses: `apps/api/bench/import_audit.py` (logic in
`src/nagame/import_audit.py`), the #9 bench (`bench/search_bench.py`,
`tests/test_search_scale.py`), and `apps/web/bench/scroll-bench.mjs`.
All scratch (source tree, library, bench DB data) lived inside the worktree
(`apps/api/.audit16/`, test database `nagame_test16` on the local pgvector
container) and was removed after the runs; the harnesses refuse non-test
databases. No product behavior changed.

## Verdicts

| Gate                               | Verdict                                                                                                                                                                                                               |
| ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 10k mixed-tree import audit        | **PASS** — every file accounted for, structure preserved, full hash sweep clean                                                                                                                                       |
| 50k facets/pagination p95 < 300 ms | **PASS steady-state** — warm p95 ≤ 136 ms all query kinds (load 6–7.6); cold first-run outliers breached once (see §2)                                                                                                |
| Scroll perf at 10k                 | **Round-2 FAIL @96 density, WAIVED by owner 2026-12-14** — 180/320 + anchor pass; 96-density p95/long breach traced to same-host API+PG saturation beside the bench browser (decodable-corpus round, #46/#47 addenda) |
| Restore drill before real imports  | **Mechanics PASS locally; offsite gate OPEN** — B2 account unconfirmed, see §4                                                                                                                                        |

## 1. Import audit (10,000-file mixed tree)

Deterministic synthetic tree (seed 16): 9,900 bulk files round-robin over
100 leaf folders (`root00`–`root19` × `sub0`–`sub4`) across 18 format kinds
(PNG/JPEG/GIF/WebP/SVG/PDF/MP4 previewable; PSD/ZIP/MP3/CR2 download-only;
BIN/TXT unknown), plus 100 specials: truncated PNG, garbage-bytes `.jpg`,
zero-byte files, mislabeled JPEG-as-`.png`/PNG-as-`.jpg`, three submissions
of identical bytes across folders, a case-collision pair (`Photos/` vs
`photos/`, `Shot.png` vs `shot.png`), hidden files/dirs (`.hidden/`,
`.DS_Store`, `Thumbs.db`, `._*`, dotfiles), one unreadable file (mode 000),
one root-level file. 25 empty dirs (incl. a 4-deep empty chain) and two
symlinks (file + dir) on top. The tree was recounted independently from the
filesystem, dry-run planned, really imported via `execute_import`, then the
DB projection, `library.json`, every `meta.json` provenance list, and every
stored original (SHA-256) were reconciled. **15/15 checks green.**

| Category                              | Count   | Notes                                                                                                                                                                                                                                                                                                                            |
| ------------------------------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Regular files on disk                 | 10,000  |                                                                                                                                                                                                                                                                                                                                  |
| Hidden/system skipped                 | 6       | incl. files under hidden dirs                                                                                                                                                                                                                                                                                                    |
| Symlink entries skipped               | 2       | 1 file link, 1 dir link (not descended)                                                                                                                                                                                                                                                                                          |
| Unreadable (failed)                   | 1       | `specials/unreadable.png`, permission denied                                                                                                                                                                                                                                                                                     |
| Submitted (readable, non-hidden)      | 9,993   |                                                                                                                                                                                                                                                                                                                                  |
| Stored as new Items                   | 9,892   | distinct SHA-256                                                                                                                                                                                                                                                                                                                 |
| Aliased duplicates                    | 101     | 100 duplicate groups: 98 intentional bulk copies (every 50th past halfway copies an earlier file) + the special cross-folder triple (1 new + 2 aliased) + 1 accidental: `Photos/shot.png` was generated with the same builder index as bulk `file-00558.png`, so the recount — not the generator's intent — correctly aliased it |
| Unsupported subset of submitted       | 3,327   | download-only + unknown — still stored, per spec                                                                                                                                                                                                                                                                                 |
| Previewable subset                    | 6,666   |                                                                                                                                                                                                                                                                                                                                  |
| Folders (tree = plan = DB = registry) | 149     | incl. all 25 empty dirs; structure diff empty                                                                                                                                                                                                                                                                                    |
| Case-collision warnings               | 2 pairs | `Photos`/`photos`, `Photos/Shot.png`/`shot.png`                                                                                                                                                                                                                                                                                  |

Partition closes exactly: 6 hidden + 1 unreadable + 9,892 new + 101 aliased
= 10,000. (Unsupported is a cross-cutting subset of submitted, not a disjoint
bucket: download-only/unknown files are ingested as Items with
`preview_status=skipped`.)

Failures listed with reasons (the only one): `specials/unreadable.png` —
plan and execute both report it twice (`unreadable:` at sniff stage and
`hash_failed:` at hash stage; path-set classification in the audit). Every
other special behaved per spec: corrupt/truncated/garbage/empty files were
stored (garbage/empty as download-only unknown; truncated PNG as previewable
with `preview_status=pending` — preview failure never fails ingest),
mislabeled files kept their true sniffed type with `filename_mismatch`.

Verification depth: SHA-256 sweep over **all 9,892 originals** (recomputed
hash = DB = `meta.json`); provenance in `meta.json` covers every one of the
9,993 submissions exactly once; each submitted file's leaf Folder is linked
to its Item (duplicates union memberships); `verify_library` reports no
drift. Timings under load 5.5→4.4: plan 1.4 s, execute 199 s
(~20 ms/submitted file), hash sweep 2.4 s.

## 2. Search scale @ 50k synthetic (#9 harness, full scale)

`bench/search_bench.py --count 50000 --reps 9`, twice, plus the
`RUN_SEARCH_SCALE=1` test path. Load average 6.0–7.6 during CLI runs,
5.2–5.6 during test-path runs (2 cores).

| Query kind        | median (2 runs) | p95 run 1 | p95 run 2 |
| ----------------- | --------------- | --------- | --------- |
| library_page      | 27–28 ms        | 90 ms     | 121 ms    |
| second_page       | 50–96 ms        | 55 ms     | 136 ms    |
| keyword           | 68–69 ms        | 74 ms     | 94 ms     |
| keyword_substring | 68–74 ms        | 102 ms    | 105 ms    |
| tags_any          | 21–26 ms        | 35 ms     | 27 ms     |
| tags_all          | 23–26 ms        | 36 ms     | 33 ms     |
| faceted_type_dims | 28–29 ms        | 35 ms     | 31 ms     |
| subtree_scope     | 40–42 ms        | 68 ms     | 44 ms     |
| facets            | 39–40 ms        | 46 ms     | 50 ms     |

All kinds p95 ≤ 136 ms in both CLI runs — inside the 300 ms gate with
headroom even contended.

**Cold-start caveat (honest miss, recorded):** the `RUN_SEARCH_SCALE=1`
test path failed twice on first-run outliers measured immediately after
bulk generation/ANALYZE — e.g. `second_page` 465 ms on its first sample
then 64–121 ms after; with reps=5 the harness p95 (nearest-rank) equals
the max, so one cold sample fails the assert. A third test-path run
(reps=9) passed with worst p95 249 ms (`library_page`, first sample; all
other kinds ≤ 134 ms). Steady-state medians across every run: 21–126 ms.
Verdict: the < 300 ms p95 gate holds steady-state on this host class;
first-query-after-cold-cache latency under external load is the residual
risk. Candidate follow-up (not filed here — measurement ticket): warm-up
queries before asserting, or accept-and-document cold outliers.

## 3. Scroll performance @ ~10k Items

Headless Chromium (snap 157) was available, so this was measured, not
deferred — via `apps/web/bench/scroll-bench.mjs` (dependency-free CDP
driver; scripted scrollTop pass with rAF frame-gap collection) against the
real stack: API + Vite dev server + the §1 library (9,892 Items), logged in
as Owner. Density slider stress at min/default/max (96/180/320):

| Density       | Pass | Median frame | Mean FPS | p95 frame | Long frames >50 ms | Loadavg |
| ------------- | ---- | ------------ | -------- | --------- | ------------------ | ------- |
| 180 (default) | 40 s | 16.8 ms      | 19.0     | 150 ms    | 241 / 769          | 3.2     |
| 96 (min)      | 30 s | 16.7 ms      | 16.1     | 267 ms    | 144 / 485          | 8.5     |
| 320 (max)     | 30 s | 16.7 ms      | 27.4     | 83 ms     | 156 / 825          | 9.3     |

Reading: the median frame is vsync-clean (16.7 ms ≈ 60 fps) at every
density — the virtualizer holds up — but p95/mean-FPS are dragged by stall
frames. Caveats that inflate those stalls, all recorded rather than hidden:
host load 3–9 on 2 cores from the parallel ticket; Vite **dev** server (no
production build); preview derivatives were never generated for the audit
library (worker lane not run), so tiles took 404 media responses
(1,121 in the API log during the passes) instead of decoding images —
image decode cost is therefore **not** represented in these numbers, while
network/layout/virtualization cost is. No honest "smooth 60fps" claim is
made from this data; re-measure on an idle host against a production build
with derivatives before promising scroll quality. Reproduction:
`NAGAME_USER=… NAGAME_PASS=… bun apps/web/bench/scroll-bench.mjs --density 180 --seconds 40`
(stack up per §5).

## 4. Restore-drill attestation (#14)

From `docs/ops/backup-restore.md` (drill record 2026-12-12, local file
restic repository, seed library via the real ingest CLI, seed container
deleted before restore):

- **Proven:** both modes end-to-end — restic restore → scratch Postgres →
  `pg_restore` (dump mode, 8 s) **or** Alembic head + `rebuild-index`
  (rebuild mode, 19 s) → Alembic head → Item count `meta.json` = DB rows
  (4 = 4) and sample SHA-256 verified. Mechanics of files → dump-or-rebuild
  → verified library work inside RTO at seed scale.
- **Not proven:** the offsite half. The same drill against **B2 has not
  run** — B2 account existence is still unconfirmed by the owner (runbook
  gate unchecked), and no full-corpus timed drill against B2 vs the 2 h
  RTO exists. Per the runbook gate, **no real files are imported until the
  offsite drill passes**; this audit imported only synthetic files into a
  scratch test database, so it neither satisfies nor violates that gate.
  v1.0 sign-off on the backup criterion remains blocked on the owner's B2
  account + app key, after which the drill is one env swap
  (`RESTIC_REPOSITORY=s3:…`) per the runbook.

## 5. Reproduction

```bash
# Import audit (50k-scale sibling: bench/search_bench.py --count 50000 --reps 9;
# test path: RUN_SEARCH_SCALE=1 pytest tests/test_search_scale.py)
cd apps/api
export TEST_DATABASE_URL=postgresql+psycopg://nagame:change-me@127.0.0.1:55449/nagame_test16
uv run python bench/import_audit.py --count 10000          # add --keep to retain scratch

# Scroll (stack: API on :8000 with the audit LIBRARY_PATH, web dev on :5173)
NAGAME_USER=<owner> NAGAME_PASS=<pass> bun apps/web/bench/scroll-bench.mjs --density 180 --seconds 40
```

Follow-up candidates spotted by this audit (for the orchestrator to file):
(a) `build_plan` double-records unreadable files in `plan.errors`
(sniff + hash stages); (b) cold first-query outliers vs the scale-test
assert (§2); (c) idle-host scroll re-measurement on a production build with
derivatives (§3); (d) B2 offsite drill (§4, owner-blocked).

## Addendum 2026-12-13 (#43) — idle re-runs + scroll prod measurement

Contended tables above are preserved unchanged; this addendum only
appends the #43 Wave-3 gate re-runs (2026-12-13, same host: aarch64,
2 cores, 11 GiB). Scratch lived in the worktree (`.audit-o8/`, local
exclude) with a disposable pgvector container (`nagame-pg-o8`, port
55543, DBs `nagame_test_o8`/`nagame_bench_o8`) — removed after.
Raw JSON outputs (27 KB total): `docs/evidence-o8/`.

**Load preconditions (honest label):** every phase recorded
loadavg₁ before/after. Sustained <2.0 was attempted (dips to
1.08–1.99 before import/sample/scroll-retry) but the host's 5-minute
loadavg stayed ~3.2 from persistent platform services (opencode/
t3/openbot; all test-stack containers idle at 0% CPU), and the
scroll/CLIP/OCR/search phases self-load a 2-core host to load₁
2.5–9. Numbers are therefore labelled near-idle/self-contended
where applicable, never fabricated idle. Other benches were stopped
per phase (scroll stack stopped before CLIP/OCR/search).

| Gate (#43)                    | Verdict                                                   |
| ----------------------------- | --------------------------------------------------------- |
| Corpus import (seed 16)       | **PASS** — 15/15 checks, same counts as §1                |
| Preview drain sample gate     | **PASS (not blocked)** — ETA 3.57 h < 4 h                 |
| Derivatives present ≥95%      | **FAIL** — 0% (see drain below); tag held                 |
| Scroll prod @10k (96/180/320) | **FAIL** — 96 p95/long + one anchor step breach; tag held |
| CLIP latency rerun            | **PASS** — see `evidence-phase0.md` addendum              |
| OCR rerun 1024 + 1080p        | **PASS** — see `evidence-phase0.md` addendum              |
| 50k search warm p95 < 300 ms  | **PASS** — all kinds p95 ≤ 88 ms                          |

### Corpus + drain sample gate

Corpus pinned by regeneration: `bench/import_audit.py --count 10000
--seed 16` (deterministic seed-16 tree, scratch DB `nagame_test_o8`,
`--keep` into `.audit-o8/audit/`). Real ingest via `execute_import`
(service path). Result identical to §1: 10,000 regular files →
9,892 stored Items, 101 duplicates, 6 hidden, 1 unreadable,
149 folders, 15/15 checks green. Timings: plan 1.278 s, execute
209.309 s (20.946 ms/submitted file), hash sweep 1.435 s. Loadavg
1.08 (wrapper) / [1.46, 3.00, 4.59] (in-report) before → 3.60 after
(own-import load).

Drain sample gate (sequential preview worker, concurrency 1, real
`process_next` light lane): first 100 distinct items took 194.84 s
over 294 attempts (mean 0.657 s, p50 0.610 s, p95 0.923 s per
attempt; retries included — failing items burn 3 attempts).
Extrapolated full-drain ETA for 6,598 preview jobs:
**3.571 h < 4 h → not blocked.**

### Preview drain (attempted, deliberate stop — deviation recorded)

The full drain was run with the same sequential worker loop. It was
**deliberately stopped** at 2026-12-13T22:03:06Z (last logged
progress: 2,700 attempts / 1,793 s; DB snapshot authoritative):
`preview_status` done **0**, failed 923, pending 5,675, skipped
3,294; preview jobs failed 921, queued 5,676, running 1;
thumb512.webp present **0**, preview.webp present **0**.

Reason: the ≥95%-derivatives precondition was already
mathematically impossible — even if all 5,675 remaining pending
items succeeded, done-rate would cap at 5,675/6,598 = 86.0% < 95%.
Every previewable kind sampled failed with generator-caused decode
errors (snapshot at 902 failed jobs: PDF `Couldn't read xref
table` 77, video ffmpeg poster 73, image `cannot decode image` /
truncated / unidentifiable 77+, SVG utf-8 tail-garbage errors) —
the seed-16 audit generator emits header+garbage-tail files, not
decodable images. Remaining items are same-generator files; burning
~3 h to reach queue-empty would only confirm 0.x%→0% exactly.
**Deviation:** preview queue was not emptied (5,675 pending remain
in the discarded scratch DB). **Derivatives precondition: FAIL
(0% < 95%).**

### Scroll @10k on production build

Setup: `bun install --frozen-lockfile` + `bun run build` in
`apps/web` (vite 8.4.2, built in 3.06 s), served by
**`vite preview` :4173** (production-built assets) proxying to a
scratch uvicorn API :8000 with the scratch `DATABASE_URL` +
`LIBRARY_PATH`. Caveat vs prod compose: prod serves the same dist
via Caddy (`webdist` volume, `infra/compose.yaml:caddy`); here the
serving layer is vite-preview, not Caddy/compose — JS/CSS assets
are the production build either way. Harness:
`apps/web/bench/scroll-bench.mjs`, 5 s warmup pass discarded per
density, then 30 s passes at 96/180/320, logged in as scratch Owner.

| Density                        | Frames | Median  | p95         | Long >50 ms     | Mean FPS | Loadavg₁ (harness start)       |
| ------------------------------ | ------ | ------- | ----------- | --------------- | -------- | ------------------------------ |
| 96                             | 1,069  | 16.7 ms | **83.3 ms** | **120 (11.2%)** | 35.6     | 4.06 (before 3.89, after 5.16) |
| 180                            | 1,192  | 16.7 ms | 50.0 ms     | 58 (4.9%)       | 39.7     | 5.16 (before 5.16, after 6.67) |
| 320                            | 1,248  | 16.7 ms | 50.0 ms     | 42 (3.4%)       | 41.5     | 6.38 (before 6.67, after 9.17) |
| 96 retry (cooled, before 1.61) | 1,140  | 16.7 ms | **66.8 ms** | **123 (10.8%)** | 37.9     | 3.95 (after 7.62)              |

Anchor check (scratch CDP script; scroll ~30% of loaded height,
change density, locate pre-change top item): 180→320 delta 1 row
(**PASS** ≤1), 320→96 delta 2 rows (**FAIL**), 96→180 delta 0 rows
(near-top, trivial). Caveat: the gallery paginates on scroll
(`scrollHeight` grew 3,249 → ~201k during passes), so the anchor
capture was at shallow loaded depth, not full-corpus depth; the
lib-level restore is unit-proven (`justified.test.ts`), this
browser step is not full-depth proof.

**Verdict vs bars (median ≤17 ms; p95 ≤50 ms; long ≤5%; anchor
≤1 row): FAIL.** Median passes at all densities in both 96 runs
(vsync-clean, replicating §3). Density 96 breaches p95 (83.3/66.8 ms)
and long-frame share (11.2%/10.8%) in both runs, including the
cooled retry started at load₁ 1.61; 180/320 sit exactly at the p95
line (50.0 ms) with long-frame share passing; one anchor step
breaches. Per the gate rule, **FAIL = honest record + follow-up,
tag held.**

Caveats (same shape as §3, still binding): derivatives are 0%, so
tiles took **404 media responses** (4,722 `status:404` media
requests in the API log during the passes) — image decode cost is
**not** represented; network/layout/virtualization/pagination
cost is. Load during passes is self-contended (Chromium + API on
the same 2 cores; load₁ climbed 4→9 across back-to-back passes) —
these are not sustained-idle numbers. No smooth-scroll claim is
made from this data.

### 50k search warm re-confirm (#21 warm-up harness)

`bench/search_bench.py --count 50000 --reps 9 --warmup 2` on a
fresh migrated scratch DB (loadavg₁ 3.19 before → 3.13 after):

| Query kind        | median   | p95      | max      | warmup (cold, reported) |
| ----------------- | -------- | -------- | -------- | ----------------------- |
| library_page      | 28.51 ms | 28.77 ms | 28.77 ms | 275.6, 41.05 ms         |
| second_page       | 56.44 ms | 60.85 ms | 60.85 ms | 61.35, 56.18 ms         |
| keyword           | 70.35 ms | 88.06 ms | 88.06 ms | 73.84, 71.24 ms         |
| keyword_substring | 68.81 ms | 73.76 ms | 73.76 ms | 68.56, 69.44 ms         |
| tags_any          | 22.90 ms | 27.59 ms | 27.59 ms | 34.75, 23.35 ms         |
| tags_all          | 24.20 ms | 27.70 ms | 27.70 ms | 27.50, 24.22 ms         |
| faceted_type_dims | 29.08 ms | 30.19 ms | 30.19 ms | 30.94, 29.85 ms         |
| subtree_scope     | 53.33 ms | 80.48 ms | 80.48 ms | 48.57, 52.24 ms         |
| facets            | 47.80 ms | 48.60 ms | 48.60 ms | 54.83, 48.60 ms         |

**Verdict: PASS** — every kind warm p95 ≤ 88.06 ms < 300 ms at
reps=9 (cold `library_page` first warmup 275.6 ms recorded, not
hidden; steady-state after warm-up is the gated figure).

### Overall #43 verdict + follow-ups

CLIP/OCR/search re-runs **PASS** their idle-vs-contended bars.
The scroll gate **FAILs and the tag is held**: (1) derivatives
precondition 0% (audit generator files are undecodable — a
corpus-generator problem, not a preview-pipeline verdict: the
pipeline correctly failed/contained every fake file, parent/DB
responsive throughout the drain attempt); (2) density-96 p95 +
long frames breach in two runs; (3) one anchor step at 2 rows
(shallow-depth caveat). Follow-ups for the orchestrator to file:
(a) decodable-corpus generation (real smallest-valid images per
kind) + scroll re-measure with derivatives ≥95% present, image
decode represented; (b) density-96 frame-time investigation once
(a) lands (404-media storm + same-host API/pagination fetch are
the prime suspects — retest with derivatives present);
(c) full-depth anchor verification after complete pagination load.
No product code changed in #43 (evidence addenda + raw JSON only);
no harness was broken by landed tickets (scratch drivers only,
uncommitted in `.audit-o8/`).

Reproduction (from worktree root; scratch DB/container per §5
shape with `nagame_test_o8`/`nagame_bench_o8`):

```bash
cd apps/api
TEST_DATABASE_URL=postgresql+psycopg://nagame:change-me@127.0.0.1:55543/nagame_test_o8 \
  uv run python bench/import_audit.py --count 10000 --seed 16 --keep \
  --work-root ../../.audit-o8/audit
uv run python bench/search_bench.py --count 50000 --reps 9 --warmup 2 \
  --database-url postgresql+psycopg://nagame:change-me@127.0.0.1:55543/nagame_bench_o8

# scroll: production build + preview against scratch API (:8000)
(cd ../web && bun install --frozen-lockfile && bun run build && \
  bunx vite preview --port 4173 --host 127.0.0.1) &
BASE_URL=http://127.0.0.1:4173 NAGAME_USER=<owner> NAGAME_PASS=<pass> \
  bun apps/web/bench/scroll-bench.mjs --density 96 --seconds 30
```

## Addendum 2026-12-14 (#46, O8b) — decodable corpus drain + scroll re-measure

O8 record above preserved unchanged (FAIL, tag held). This addendum
re-runs only the two failed halves honestly: a **decodable** corpus
(real Pillow JPEG/PNG) replaces the seed-16 header+garbage tree, previews
drain for real, and scroll is re-measured with derivatives present.
Scratch lived in the worktree (`.audit-o8b/`, gitignored) with a disposable
pgvector container (`nagame-pg-o8b`, port 55553, DB `nagame_test_o8b`) —
removed after. Raw JSON (9.4 KB total): `docs/evidence-o8b/`.
New committed bench: `apps/api/bench/decodable_corpus.py` (bench/docs
only in this ticket; no product code changed).

**Load preconditions (honest label):** loadavg₁ recorded before/after
every phase. The host floor sat ~3.0 from persistent platform services
(2 cores); phases self-loaded to 2.5–7.5. Cooled retries (harness start
load₁ 1.8–3.0) are reported alongside load-stacked primary passes.

| Gate (#46)                    | Verdict                                                        |
| ----------------------------- | -------------------------------------------------------------- |
| Decodable corpus import       | **PASS** — 10,000 generated = 10,000 stored, sweep clean       |
| Drain sample gate (100 → ETA) | **PASS (not blocked)** — ETA 3.83 h < 4 h                      |
| Derivatives present ≥95%      | **PASS** — 100% done, thumb512 + preview present 10,000/10,000 |
| Scroll prod @10k (96/180/320) | **FAIL** — p95 + long frames breach all densities, both runs   |
| Deep anchor Δ≤1 row           | **FAIL** — 180→320 Δ1 pass; 320→96 anchor lost; 96→180 Δ4      |

### Decodable corpus

Deterministic (seed 46; per-file RNG seeded by index, so bytes are
worker-count independent). Landscape/portrait/square ≈ 60/30/10,
JPEG/PNG 75/25, noisy gradients sized for ~200–800 KB realistic files.
Imported via the real `execute_import` path; reconciled against DB +
hash sweep over every stored original.

| Metric                   | Value                                                                         |
| ------------------------ | ----------------------------------------------------------------------------- |
| Generated files          | 10,000 (jpg 7,491 / png 2,509; landscape 5,961 / portrait 3,077 / square 962) |
| Size KB min / mean / max | 163.5 / 416.5 / 801.9 (9,936/10,000 in the 200–800 KB band)                   |
| Total bytes              | 4,264,880,571 (4.0 GiB source; library 8.2 GiB after drain)                   |
| Generation time          | 702.4 s (2 workers)                                                           |
| Execute import           | 246.2 s (24.6 ms/file); errors **[]**, duplicates 0                           |
| DB items / hash sweep    | 10,000 / 10,000 verified, 0 bad — **reconciled**                              |
| Loadavg₁                 | 2.96 before → 5.43 after (own-import load)                                    |

### Drain sample gate + full drain

Sample (sequential `process_next` light lane, preview handler as in
`nagame.worker`): first 100 distinct items took 137.76 s over **100
attempts (zero retries** — every real JPEG/PNG decoded first try, unlike
O8 garbage). Per-attempt mean 1.378 s, p50 1.151 s, p95 2.954 s,
min 0.885 s, max 5.818 s. Extrapolated sequential ETA for 10,000 jobs:
**3.827 h < 4 h → not blocked** (load₁ 2.83 before → 3.64 after).

Full drain via 2× `python -m nagame.worker` (`INBOX_WATCH=false`,
scratch `DATABASE_URL`/`LIBRARY_PATH`; deviation from O8's single
sequential loop, recorded — both workers claim via `SKIP LOCKED`, each
job still runs the capped preview child). Launched
2026-12-13T22:47:40Z; queue observed empty 2026-12-14T00:47:12Z
(**≈1.99 h** for the remaining 9,900 items = 1.38 items/s aggregate,
0.725 s/item aggregate — per-worker sequential ≈ sample rate, as
expected on 2 cores). load₁ held ~3.0–4.3 during the drain (floor ~
3.0 + 2 workers). Final: `preview_status` **done 10,000 (100%)**,
failed/pending/skipped 0; preview jobs done 10,000; `thumb512.webp`
present 10,000/10,000, `preview.webp` present 10,000/10,000.
**Derivatives precondition: PASS (100% ≥ 95%).**

### Scroll @10k on production build, derivatives present

Setup as in O8: `bun install --frozen-lockfile` + `bun run build`
(vite built in 3.98 s), `vite preview` :4173 (prod-built assets; same
Caddy-vs-preview caveat as O8 — assets identical either way) proxying
to scratch uvicorn API :8000 with scratch DB + library. 5 s warmup
passes per density discarded (saved in `evidence-o8b/`), then 30 s
passes. Image decode cost is now **represented** (real WebP derivatives).

| Density | Run          | Frames | Median      | p95         | Long >50 ms     | Loadavg₁ at harness start |
| ------- | ------------ | ------ | ----------- | ----------- | --------------- | ------------------------- |
| 96      | primary      | 714    | 16.7 ms     | **150 ms**  | **159 (22.3%)** | 3.00                      |
| 180     | primary      | 831    | 16.7 ms     | **99.9 ms** | **177 (21.3%)** | 4.48                      |
| 320     | primary      | 880    | **33.2 ms** | **66.7 ms** | **120 (13.6%)** | 6.27                      |
| 96      | cooled retry | 736    | 16.7 ms     | **150 ms**  | **146 (19.8%)** | 2.02                      |
| 180     | cooled retry | 809    | 16.7 ms     | **100 ms**  | **194 (24.0%)** | 2.98                      |
| 320     | cooled retry | 917    | 16.8 ms     | **66.7 ms** | **103 (11.2%)** | 2.80                      |

Media: **0 × 404** across the whole scroll phase — scratch API log
shows 11,308 `/media/` requests, all 200 (derivatives present; contrast
O8's 4,722 media 404s). The only 404s in the log are an external
platform `/health` poller, unrelated.

**Deep-scroll anchor** (scratch CDP driver, same harness family):
scrolled to bottom until `scrollHeight` stable at 180 — **80 s,
scrollHeight 318,326** (all pages loaded; O8's capture was shallow) —
then parked at 50% depth (scrollTop 159,163) and changed density
measuring the captured anchor tile's viewport-row drift:

| Step                                                    | Result                                                  | Verdict  |
| ------------------------------------------------------- | ------------------------------------------------------- | -------- |
| 180 → 320 (scrollHeight 318,326 → 837,074)              | anchor found, row offset 2 → 3, **Δ1**                  | PASS     |
| 320 → 96 (scrollTop 419,584 → 13,417; height → 106,289) | anchor **not rendered** — viewport collapsed toward top | **FAIL** |
| 96 → 180 (from the recaptured near-top position)        | anchor found, offset 2 → 6, **Δ4**                      | **FAIL** |

Anchor-session media: 2,988 requests, 0 × 404. (Deviation recorded: a
first anchor invocation's output was piped to `head` and discarded
before saving; the saved run above is the complete re-run.)

**Verdict vs bars (median ≤17 ms; p95 ≤50 ms; long ≤5%; anchor Δ≤1):
FAIL.** Median passes in the cooled retries at all densities (primary
320's 33.2 ms was load-stacked at start load₁ 6.27 and is recorded as
such), but **p95 and long-frame share breach at every density in both
runs** — including cooled retries started at load₁ 1.8–3.0, so host
load alone does not explain it. With real derivatives the numbers are
_worse_ than O8's derivative-less run (96 p95 83→150 ms; 180 p95
50→100 ms): O8 understated scroll cost because tiles 404'd instead of
decoding. Anchor restore holds 180→320 at full depth but loses
position entirely on 320→96, where scrollHeight shrinks ~8×
(837,074 → 106,289) — a restore/clamp failure candidate, not measured
away by the shallow-load caveat this time.

### Overall #46 verdict + follow-ups

Derivatives gate **PASS** (the pipeline decodes real images at scale:
10,000/10,000 first-try in the sample and a clean full drain). Scroll
gate **FAIL — tag gate FAIL, tag stays held.** Finding (reported, not
fixed — evidence-only ticket): with derivatives present, frame-time
breaches are broad and reproducible cooled, implicating product-side
costs — main-thread decode/layout of dense thumb grids and/or
anchor-restore behavior when density shrinks total height — rather
than host contention or missing derivatives (both now excluded).
Follow-ups for the orchestrator to file: (a) scroll-perf investigation
with derivatives (thumb-tier/overscan/decode scheduling on the gallery
path) and re-measure; (b) density-decrease anchor-restore fix +
full-depth regression check; (c) optionally re-measure on a
less-contended host to bound the same-host API effect (11,308 media
requests served from the same 2 cores as Chromium) — but the cooled
retries say this is not the whole story.

Reproduction (from worktree root; scratch DB/container per O8 §5 shape
with `nagame_test_o8b` on :55553, library under `.audit-o8b/`):

```bash
cd apps/api
DATABASE_URL=postgresql+psycopg://nagame:change-me@127.0.0.1:55553/nagame_test_o8b \
  uv run python bench/decodable_corpus.py --count 10000 --seed 46
# sample gate: sequential process_next loop, first 100 distinct items;
# drain: 2x DATABASE_URL=… LIBRARY_PATH=…/.audit-o8b/library \
#   INBOX_WATCH=false uv run python -m nagame.worker &
# scroll: prod build + vite preview :4173 against scratch API :8000
BASE_URL=http://127.0.0.1:4173 NAGAME_USER=<owner> NAGAME_PASS=<pass> \
  bun apps/web/bench/scroll-bench.mjs --density 96 --seconds 30
```

## Addendum 2026-12-14 (#47, O8c) — scroll perf investigation + optimization

O8b record above preserved unchanged (FAIL, tag held). This ticket
profiles the reproduced scroll failures with derivatives present,
fixes the indicted causes in product code, and re-measures at 3k
(iteration) then 10k (final confirm, seed-46 corpus extended by
append-generating indices 3000–9999 + sample-gated drain).
Scratch lived in the worktree (`.audit-o8c/`, local-excluded) with a
disposable pgvector container (`nagame-pg-o8c`, port 55563) —
removed after. Raw JSON (33 KB): `docs/evidence-o8c/`. Serving as
in O8/O8b: production build via `vite preview` :4173 proxying to
scratch uvicorn :8000 (prod-compose Caddy caveat unchanged).

**Load preconditions (honest label):** the host was not alone
(other sessions' build/test storms saturated the 2 cores for long
stretches, loadavg₁ 8–15; quiet windows load₁ ~1.5–4). Every run
records start loadavg; hot runs are labelled. The 10k drain was
storm-paced at 0.25–0.40 items/s for ~50 min, then completed at
~1.47 items/s on a quiet host (resumed after the first session
died at 6991/10000). Append-batch sample gate (100 distinct,
load₁ 4.5→7.9 under tenant load): mean 2.443 s → sequential ETA
4.68 h for the remaining 6900, above the 4 h precedent bound;
proceeded on 2 workers at measured aggregate throughput
(1.9× solo at 3k) — deviation recorded, not hidden.

| Gate (#47)                              | Verdict                                  |
| --------------------------------------- | ---------------------------------------- |
| Profile indictment w/ numbers           | **DONE** — below                         |
| Fixes landed, no regressions            | **DONE** — commit `78c8113`; gates below |
| Scroll @3k (96/180/320)                 | **PASS** all densities (final code)      |
| Scroll @10k final confirm               | **FAIL @96** (p95/long); PASS @180/@320  |
| Deep anchor Δ≤1 @10k (all pages loaded) | **PASS** — drift 0 all steps             |

### Corpus

3k (seed 46): generated 3000 (238.7 s), imported via
`execute_import` (64.4 s, errors [], sweep 3000/3000). Sample
gate: 100 attempts, zero retries, mean 1.458 s → sequential ETA
1.215 h < 4 h. Drain 2× worker: 3000/3000 done, all tiers present.
10k extension: append-generated 7000 (742 s), imported (490 s,
7000 new / 3000 duplicates / 0 errors, DB 10,000), drained to
10000/10000 done with thumb128/thumb512/preview present
10000/10000. (The first 3000 got thumb128 via a scratch backfill
using the product's own `preview_child._resized`; the 7000 were
generated natively by the patched pipeline.)

### Profile indictment (BEFORE, 3k, derivatives present)

Stock BEFORE (base 68e1477): 96 p95 83.3 ms/long 7.6%, 180
83.3/13.9%, 320 66.7/7.7% — replicating O8b at 3k. Instrumented
passes + microbench indict:

1. **ThumbHash JS decode per tile mount** — `thumbhashDataUrl`
   (atob + DCT→PNG dataURL) **0.52 ms/op** uncontended vs
   header-only average-RGBA **0.0004 ms/op**. ~2000 tile mounts
   per 15 s pass at every density (2 `<img>` each incl.
   placeholder); at 96 a bench jump mounts ~65–110 tiles, so
   decode alone ≈35–70 ms/jump frame.
2. **Thumb-tier pixel overshoot** — height-only tier choice:
   natural px / CSS px measured **5.8× @96, 6.6× @180,
   11.0× @320** (143 KB/tile fetched @320).
3. **React render churn** — `GalleryTile` unmemoized (whole
   subtree re-rendered per scroll frame) plus a per-tile
   `loaded`-state fade re-render. Longtasks blocked 44% of
   15 s passes @96/@180 (max 576 ms); CDP trace tops are
   FunctionCall/EventDispatch (React commits), layout/paint minor.
4. **Anchor capture after DOM clamp** — 320→96 at 50% depth:
   scrollTop 126,809 → **3,842** (top idx 1521→361; 3,842 ≈
   12.4% of new height = anchor of the already-clamped
   scrollTop). The passive effect read live `scrollTop` after
   the browser clamped it to the shrunken content. Lib math
   was correct; capture timing was the bug.

### Fixes (commit `78c8113`, TDD)

- ThumbHash placeholder = **average color** (header-only decode)
  as the tile Link background — no DCT/PNG/one less `<img>` per
  tile. Tradeoff: solid color behind the thumb, visible only
  until the local thumb paints.
- `thumbTierForSize(w,h,dpr)` per tile box (≤2× DPR clamp) +
  new backend **`thumb128`** long-edge tier with upward
  fallback chain on 404 (older libraries still serve thumbs).
  @96 px overshoot: 5.8× → 1.6× (thumb128 tiles) / 3.2× (256).
- `React.memo` tile; drop loaded-fade state/transition; tile
  box merged into Link (−2 DOM nodes/tile); overscan 3→1.
- Anchor: track `scrollTop` on scroll events; restore in
  `useLayoutEffect` from the pre-change position.
- Measured and NOT kept: row CSS containment, `fetchPriority=
  "low"`, overscan 0, page limit 500 (all ≤ noise or worse @10k/96).

### Re-measure

3k final code (stock harness): 96 p95 **49.9**/long **3.3%**
(load₁ 6.70), 180 **33.4/1.3%** (8.84), 320 **33.4/1.8%** (9.77)
— PASS all. Round-1 code still failed @96 (66.7/7.7%).

**10k final confirm** (primary runs; bars median ≤17, p95 ≤50,
long ≤5%):

| Density | Median  | p95         | Long               | Start load₁ | Verdict  |
| ------- | ------- | ----------- | ------------------ | ----------- | -------- |
| 96      | 16.7 ms | **66.6 ms** | **85/1265 (6.7%)** | 3.78        | **FAIL** |
| 180     | 16.7 ms | 50.0 ms     | 38/1282 (3.0%)     | 6.03        | PASS     |
| 320     | 16.7 ms | 33.4 ms     | 27/1484 (1.8%)     | 7.61        | PASS     |

96 retries (loads 3.1–6.4): p95 66.6 in 5/6 runs (50.1 once),
long 5.6–7.1% in all — robust FAIL, not a load flake. Exonerated
by experiment at 10k/96: packRows repack (0.54 ms measured),
page size (500 worse: 83.4/15.8%), overscan 0/1/3 (no diff),
fetchPriority (no diff), HTTP-cache warmth (profile is
temp-per-spawn; media counts equal across back-to-back runs).

Deep anchor @10k (scrollHeight @180 331,881, all pages loaded,
parked 50%): 180→320 drift 0, **320→96 drift 0** (416,858 →
53,426 — the step that collapsed pre-fix), 96→180 drift 0.
**Anchor gate PASS.**

### Gates

`mise run check` on the exact committed tree (`78c8113`):
pins/gen-api/ruff/pyright/check-types/vitest-full green;
pytest 364 passed with the **same 5 `test_logging` failures
reproduced at base 68e1477** (full-suite-only; pass standalone);
ultracite red only on 13 pre-existing docs files at base
(unmodified here; this ticket's files clean). E2E golden paths
(`mise run e2e`, own disposable DB): **5 passed**.

### Root cause (remaining @10k/96) + follow-ups

At 96 the bench jump mounts ~65–100 tiles/frame; at 10k the
same-host API+Postgres serving those tiles (100 search appends

- ~10k media requests, each with auth + item DB lookups in a
  single uvicorn worker) saturates the 2 cores alongside Chromium
  (media server durations ~130 ms mean under bench load), stretching
  burst frames to 4 vsyncs (66.6 ms) with long share 5.6–7.1%. The
  delta vs 3k (PASS) is corpus-scale server/pagination load on the
  same cores, not tile code (all tile-side experiments above were
  neutral at 10k). Follow-ups for the orchestrator to file:
  (a) re-measure via prod compose (Caddy HTTP/2 + api/worker/db
  containers) to bound the vite-preview+uvicorn same-host effect —
  the O8b (c) caveat, still open;
  (b) cheaper media serving under scroll load (e.g. short-TTL
  in-process cache for the per-request session/item lookups —
  security-sensitive, needs care) or direct static derivative
  serving in compose;
  (c) if still failing on a quiet host via compose: function-name
  trace of append commits + pagination prefetch distance tuning.

**Verdict vs bars @10k (median ≤17 ms; p95 ≤50 ms; long ≤5%;
anchor Δ≤1): FAIL — 96 density breaches p95 + long-frame share
in all runs; 180/320 and anchor pass. Scroll tag gate FAIL,
tag stays held.** The landed fixes are real (3k PASS all
densities; anchor collapse fixed at full depth; BEFORE→AFTER
@96 p95 83→50 ms at 3k) but do not clear the 10k/96 bar on this
host/serving shape. Reproduction: extend corpus per O8b §5 shape
with `decodable_corpus.py` (+append indices 3000–9999), drain
2× worker, then `bun apps/web/bench/scroll-bench.mjs` per density
against prod build + vite preview (scratch DB/container removed
after this run; regenerate per reproduction).

**Owner waiver (2026-12-14):** gate waived with documented root
cause — the 96-density breach reproduces only when the bench
browser shares the 2-core host with the API+PG serving the burst
(single uvicorn worker saturating beside Chromium; client-side
causes exonerated by profile: packRows, tier sizing, ThumbHash,
overscan, memoization all neutral-to-fixed). Median frame and
180/320 densities pass even on this host; real clients decode on
their own CPU. Follow-ups (a)–(c) above remain valid post-v1.0
(prod-compose re-measure, cheaper media serving) but do not block
the tag. Derivatives gate (100% done @10k) stands PASS.
