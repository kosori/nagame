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

| Gate                               | Verdict                                                                                                                |
| ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| 10k mixed-tree import audit        | **PASS** — every file accounted for, structure preserved, full hash sweep clean                                        |
| 50k facets/pagination p95 < 300 ms | **PASS steady-state** — warm p95 ≤ 136 ms all query kinds (load 6–7.6); cold first-run outliers breached once (see §2) |
| Scroll perf at 10k                 | **Measured, contended** — median frame vsync-clean at all densities; p95 inflated by stalls under load (see §3)        |
| Restore drill before real imports  | **Mechanics PASS locally; offsite gate OPEN** — B2 account unconfirmed, see §4                                         |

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
