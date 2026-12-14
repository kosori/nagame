# Phase-0 evidence gates — results (ticket #3)

Measured 2026-12-12 on the target host class: Linux aarch64 (kernel
7.0.0-1017-oracle), 2 cores, 11 GiB RAM. **Contention warning:** this
host is shared — tickets #4/#5/#6 implementers ran concurrently and
load average sat at **5–10 on 2 cores during every CPU timing below**.
Latency numbers are therefore contended upper bounds. Prefer the
minimum/p50 of repeated runs; an idle-host re-run of the CLIP/OCR
latency figures is recommended before any ETA is promised in product
copy. Server-side pgvector timings were stable across three runs and
are least affected.

Harnesses: `scripts/evidence/` (see its README for exact commands).
All bulk artifacts (models, samples, venvs) lived outside the repo.

## Verdicts

| Gate                    | Verdict                                                                   |
| ----------------------- | ------------------------------------------------------------------------- |
| CLIP FP32 numerics      | **PASS** — finite, variance > 0, deterministic, golden cosine ≥ 0.99      |
| CLIP throughput         | Measured (contended); 10k backfill ETA ≈ 2.5 h at mean under load         |
| INT8 eligibility        | **FAIL** — top-10 overlap 0.80 < 0.90 gate; no INT8 adoption              |
| RapidOCR throughput     | Measured (contended); EN stack reads correctly at both resolutions        |
| Python 3.13 conditional | **PASS → flipped to 3.13** (details below)                                |
| pgvector exact scan     | **PASS** — p50 36 ms unfiltered @50k×512; HNSW decision recorded          |
| Preview containment     | **PASS** — caps/timeout kill only the child; parent + Postgres responsive |

## 1. CLIP FP32 (OpenCLIP ViT-B/32 ONNX, CPU aarch64)

Pinned model: `onnx-community/CLIP-ViT-B-32-laion2B-s34B-b79K-ONNX`
rev `de693d0c5a5b263ae94ece9bf751e0cda14305d8`, file `onnx/model.onnx`
(605,554,901 bytes, sha256
`2cf072dd3df318189ec5d0c0e93b7a277279c10cd7838ff5593c6d93485a790e`).
onnxruntime 1.32.0, CPython 3.12.16, intra-op threads = 2.

The merged graph needs text inputs on every run, so the vision-only
subgraph was extracted (`extract_vision.py`, backward reachability
prune): 351,601,799 bytes, sha256
`dffbd0ca6dffdd64e6e468f39c249c754966ffe12099b00625769dc8c7b40904`.
Equivalence vs merged `image_embeds`: cosine min 1.0 (0.9999999999999998).

On 32 generated pattern images (512-d embeddings):

- finite: **true** (no NaN/Inf — the Immich-ARM-NaN failure mode absent)
- per-dim variance across the set: mean 5.50e-4, min 3.93e-5 (**> 0**)
- deterministic repeat (rerun 8 images): cosine min **1.0**
- golden cosine vs independent torch OpenCLIP run (laion
  `CLIP-ViT-B-32-laion2B-s34B-b79K` checkpoint, torch 2.15.0+cpu,
  OpenCLIP's own preprocess): **mean 0.9990, min 0.9959** (≥ 0.99 ✓)
- caption retrieval sanity: caption-group top-1 **32/32** (exact-index
  top-1 is 8/32, expected: 4 images share each of the 8 kind captions)

Per-image latency, vision tower only, two runs under load 5–10:

| run | mean   | p50    | p95    | 10k ETA @mean | 10k ETA @p95 |
| --- | ------ | ------ | ------ | ------------- | ------------ |
| 1   | 0.89 s | 0.80 s | 1.49 s | 2.48 h        | 4.14 h       |
| 2   | 0.93 s | 0.86 s | 2.04 s | 2.57 h        | 5.68 h       |

(Ignored first merged-graph run: 1.82 s mean included a dummy text-tower
forward per image.) Idle-host latency is expected to be well under
these contended figures; the spec's "CLIP hours for ~10k" budget holds
even at these inflated numbers.

## 2. INT8 eligibility (dynamic quantization, image tower)

Method (proven, committed as `clip_gate.py`): `quantize_dynamic`
(QInt8) the vision FP32 graph → 88,603,106 bytes (sha256
`c4b0f1273d7eb618d798a28ffd097031b79c1ebc4eb6e8565a673d7d8b817080`),
embed the same 32 images, rank with FP32 text embeddings as queries,
measure top-10 overlap INT8 vs FP32 per query. Gate: mean ≥ 0.90.

Result: **mean overlap 0.80, min 0.70 → FAIL.**
FP32-vs-INT8 embedding cosine: mean 0.9289, min 0.8644.
INT8 latency mean 0.20 s (~4.4× faster) — irrelevant, rejected by gate.

**Decision: no INT8 adoption.** FP32 is the baseline. Re-run this exact
method on real corpus samples before any future INT8 reconsideration.
Caveat: 32 abstract patterns produce near-tie ranks within caption
groups, which makes overlap harsh; but 0.80 is far enough below 0.90
(and cosine 0.93 confirms real drift) that the verdict is not marginal.
A merged-graph INT8 run with the earlier caption set gave 0.83 — same
conclusion.

## 3. RapidOCR EN throughput

`rapidocr-onnxruntime==1.4.4` (bundled PP-OCR det/cls/rec, CPU,
`use_angle_cls=False`), CPython 3.12.16. Corpus: 60 generated
1920×1080 text images (pangrams, title + footer). Intended working
resolution = downscale long edge to **1024** before detection (Phase-0
decision input; spec mandates downscaling, this gate fixes 1024 as the
intended value), plus a native-1080p datapoint. Run 1, load ≈ 8–9:

| resolution                       | mean   | p50    | p95     | img/min @mean | 10k ETA @mean |
| -------------------------------- | ------ | ------ | ------- | ------------- | ------------- |
| 1024 long edge (intended), run 1 | 5.16 s | 4.17 s | 11.32 s | 11.6          | 14.3 h        |
| 1024 long edge (intended), run 2 | 4.93 s | 4.61 s | 10.89 s | 12.2          | 13.7 h        |
| 1920×1080 native, run 1          | 7.08 s | 6.87 s | 10.74 s | 8.5           | 19.7 h        |
| 1920×1080 native, run 2          | 6.30 s | 6.33 s | 9.45 s  | 9.5           | 17.5 h        |

All 60 images produced text at both resolutions (mean 8.0 boxes) —
the EN stack genuinely reads, not vacuously fast. These latencies are
the most contention-inflated numbers in this doc (load 8–9 on 2 cores);
treat as upper bounds pending the idle re-run. Even contended, OCR at
1024 stays within the spec's "OCR 1–2 days serialized for ~10k"
envelope.

## 4. Python 3.13 conditional — PASS, flipped to 3.13

Under uv-managed CPython **3.13.18 / aarch64** (`python313_gate.sh`):

1. `uv pip install rapidocr-onnxruntime==1.4.4` — **OK** (despite the
   package's declared `requires_python >=3.6,<3.13`; uv 0.13.14
   tolerates it in pip-style installs).
2. OCR smoke on a sample — **reads text** (7 boxes, pangrams correct).
3. Project resolution — a throwaway project with
   `requires-python >=3.13,<3.14` depending on
   `rapidocr-onnxruntime==1.4.4`: `uv lock` + `uv sync` — **OK**.

Gate criterion ("3.13 iff full OCR stack passes on ARM64") met →
**all pins flipped together**:

- `apps/api/pyproject.toml`: `requires-python >=3.13,<3.14`, Ruff
  `target-version = "py313"`, Pyright `pythonVersion = "3.13"`
- `apps/api/.python-version`: `3.13`
- `infra/Dockerfile.api`: `python:3.13-slim` (both stages)
- `apps/api/uv.lock`: regenerated (`requires-python ==3.13.*`)
- `mise.toml`: no Python pin exists (uv owns Python by design) —
  nothing to flip.
- `README.md` / `CODING_STANDARDS.md`: wording updated.

`mise run check` exits **0** on 3.13 (after the flip): pins ✓, API
drift ✓, ultracite ✓, ruff check+format ✓, pyright 0 errors ✓,
TS check-types ✓, vitest 2 passed, pytest 5 passed / 1 skipped.
The flipped image also builds and runs:
`docker build --platform linux/arm64 -f infra/Dockerfile.api apps/api`
succeeds and the resulting image reports CPython 3.13.18.
(Worktree caveat: JS `node_modules` was borrowed via symlink from a
sibling worktree because the shared `/tmp` tmpfs hit its quota —
EDQUOT — during `bun install`; same lockfile, all JS stages green.
Fresh-clone `bun install --frozen-lockfile` on an uncontended host is
the reproduction path.)

Risk recorded: upstream `rapidocr-onnxruntime` metadata still declares
`<3.13`. If a future uv or PyPI change makes resolution refuse the pin,
fallback per spec is 3.12 + direct pinned ONNX OCR models (or a newer
RapidOCR pin). The flip is one commit and fully revertible.

Integration note: after merging `codingcodax/integration` (#4/#5/#9,
which added e.g. `argon2-cffi`), the merged lock initially carried
only cp312 wheels for `cffi` (generated under 3.12) and
`uv lock --check` still passed — wheel recording is per-interpreter.
`uv lock --upgrade-package cffi` refreshed it (cffi 2.1.1 ships cp313
aarch64 wheels); merged tree then syncs and passes ruff/pyright/
pytest on 3.13. Lesson: regenerate, don't hand-merge, `uv.lock` after
a requires-python change.

## 5. pgvector @ 50k × halfvec(512)

Container: `pgvector/pgvector:0.8.7-pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd`
(the compose index digest), extension 0.8.7, PG 17.12 aarch64.
Corpus: 50,000 × `halfvec(512)` (56 MB table), deterministic sin-hash
vectors (seeded generation; 1000/1000 distinct in spot check),
`bucket = id % 100` gives exact 1% / 10% filtered subsets.
25 repetitions per shape, server-side timing.

Exact scan (no index):

| shape                      | p50     | p95     | min     |
| -------------------------- | ------- | ------- | ------- |
| unfiltered                 | 36.3 ms | 52.4 ms | 32.0 ms |
| filtered 1% (bucket = 42)  | 9.5 ms  | 11.4 ms | 8.9 ms  |
| filtered 10% (bucket < 10) | 11.8 ms | 14.5 ms | 11.5 ms |

Reproduced across three runs (unfiltered p50 32.7–36.3 ms) under load
5–8 — the scan is cache-resident and short.

HNSW (`m=16`, `ef_construction=64` — pgvector 0.8.7's option name,
`maintenance_work_mem=512MB`):

- build: **96.5 s**, index size 65 MB
- unfiltered: p50 1.36 ms, p95 4.45 ms
- filtered 10% + iterative scan (`relaxed_order`,
  `max_scan_tuples=20000`, `ef_search=64`): p50 3.32 ms, p95 5.24 ms
- filtered 1% + iterative scan: p50 **29.8 ms**, p95 51.3 ms — _worse
  than exact filtered scan (9.5 ms)_
- recall spot-check (probe = row 4242, default `ef_search=40`):
  HNSW top-10 ∩ exact top-10 = 6/10 on synthetic vectors

**Decisions recorded:**

- Exact-scan `halfvec` ranked search (the Kist/ai pattern) is
  comfortably interactive at 50k — both unfiltered (~36 ms p50) and
  filtered (~10 ms). **Exact scan is viable as the default at this
  scale**, consistent with the spec's 50k synthetic budget.
- **HNSW is not adopted for highly selective filtered shapes**: at 1%
  selectivity, iterative-scan HNSW loses to exact scan. For
  unfiltered (and ≤10%-filtered) semantic search HNSW is 10–25×
  faster than exact, available if unfiltered ANN p95 ever matters.
- Revisit thresholds: ≥200k rows, or measured exact p95 approaching
  the 300 ms facet budget at 50k synthetic (v1.0 exit gate).
- Query shapes noted: cosine `<=>`, `ORDER BY ... LIMIT 10`, bucket
  predicate for pre-filtering; when HNSW+filter is used in future it
  must set `hnsw.iterative_scan='relaxed_order'` +
  `hnsw.max_scan_tuples` explicitly or filtered queries silently
  return partial results.

Caveats: synthetic vectors are near-uniform (real CLIP embeddings are
clustered; exact-scan _cost_ is distribution-independent, HNSW
_traversal/recall_ is not). Probe was an in-table row (distance-0
self-match may flatter HNSW). Container needed `--shm-size=1gb` for
the 512 MB `maintenance_work_mem` build — the repo compose `db`
service sets no `shm_size` (Docker default 64 MB) and would hit
"could not resize shared memory" on index builds. **Flagged for the
compose hardening ticket; not changed here (out of scope).**

> Footnote (2026-12-13, #18): resolved — `infra/compose.yaml` `db` now
> sets `shm_size: "1gb"` (a ceiling, not a reservation; the 512 MB
> `maintenance_work_mem` index builds above are why), and
> `scripts/restore-drill.sh`'s scratch Postgres gained
> `--shm-size=1gb` parity. The harness already used `--shm-size=1gb`.
> Historical text above is unchanged.

## 6. Adversarial preview containment

Harness (`preview_containment.py`): child process-group with
`RLIMIT_AS` = 1 GiB, `RLIMIT_CPU` = 20 s; parent wall-clock timeout →
`SIGKILL` to the process group. Parent stands in for API (loopback
HTTP responder) and checks real Postgres (`SELECT 1` in the evidence
container) after every case.

| case                                                      | outcome                         | child        | parent HTTP | Postgres |
| --------------------------------------------------------- | ------------------------------- | ------------ | ----------- | -------- |
| 50MP progressive JPEG (7071×7071, 12.8 MB), generous caps | decoded in 3.0 s under caps     | exit 0       | ✓           | ✓        |
| same file, 1 s timeout                                    | **killed by parent** at 1.016 s | SIGKILL (-9) | ✓           | ✓        |
| corrupt JPEG (2 KB garbage)                               | child fails fast (1.5 s)        | exit 3       | ✓           | ✓        |

**PASS**: caps and timeout kill only the child; API-surrogate and
Postgres remain responsive throughout. (Queue-drain behaviour proper
belongs to the ingest ticket's job seam; this gate proves the
process-containment primitive it will rely on.)

Partial coverage note: the ticket's "huge PDF" case was not generated
— PDF preview extraction is an ingest-ticket concern; the JPEG cases
prove the containment mechanism that gate exists to validate.

**Addendum 2026-12-13 (#21): huge-PDF containment case added.** The
partial-coverage note above is superseded for the PDF grandchild path:
`make_samples.py` now emits `huge.pdf` (30 pages, 3000×2000-page
rasters at 150 dpi, 2,954,729 bytes), and the containment child
dispatches `.pdf` to the production-shaped `pdftoppm -png -r 150 -f 1
-l 1 -singlefile` command (poppler prerequisite, noted in
`scripts/evidence/README.md`) under the same `RLIMIT_AS`/`RLIMIT_CPU`
caps and parent-timeout kill. Rerun on this host (load average ≈ 13 on
2 cores, timings are contended upper bounds): generous-caps case
exit 0 in 1.371 s (`rasterized page 1: 3000x2000`); 1 s-timeout case
killed by parent (SIGKILL) at 1.025 s; parent HTTP and Postgres
responsive after every case (`all_contained: true`). The service
layer gained the matching tests (`test_preview.py`): the huge PDF
ingests, previews `done`, and the next queued item still drains; under
starved 32 MB caps it lands `failed` and `retry_preview` under normal
caps completes it. The pdftoppm grandchild path is contained exactly
like the JPEG path — no product preview changes were needed.

## ADR inputs (spec criterion)

- Truth-split (files + `meta.json` truth, Postgres projection):
  nothing in these measurements contradicts it; pgvector-as-projection
  latencies above are comfortably inside budget. **Confirmed, no flag.**
- Exposure (Tunnel/Access) and color (OKLab) ADRs: no gate in this
  ticket touches them — **no evidence either way; not flagged.**
- One infra flag (not an ADR): compose `db` needs `shm_size` ≥ 1gb
  before any `maintenance_work_mem=512MB` index build (see §5).

## Reproduction

`scripts/evidence/README.md` has the exact command sequence. Headline
pins: CLIP sha256s in §1; pgvector digest in §5; rapidocr 1.4.4;
CPython 3.13.18 (gate venv) / 3.12.16 (CLIP+OCR measurement venvs,
pre-flip); onnxruntime 1.32.0; torch 2.15.0+cpu + open_clip (golden
reference only).

## Addendum 2026-12-13 (#43) — CLIP/OCR idle re-runs

Contended tables above are preserved unchanged; this addendum only
appends the #43 re-runs (2026-12-13, same host class aarch64/2 cores,
evidence cache `~/nagame-evidence-cache`, venv312 CPython 3.12.16,
onnxruntime 1.32.0, rapidocr-onnxruntime 1.4.4 — the original
measurement venv, for comparability).

**Load precondition (honest label):** sustained loadavg₁ < 2.0 was
_attempted_ per phase (1-minute load dipped to 1.28–1.99 before
several phases) but not sustainably achievable: the 5-minute loadavg
stayed ~3.2 all session from persistent platform services
(opencode/t3/openbot servers; all nagame containers idle at 0% CPU),
and each measurement's own 2-thread inference raised load₁ to ~3.
Numbers below are therefore near-idle/self-load, not pure idle —
and still far under the contended bounds, so the ≤-contended
verdicts are robust (true idle would be ≤ these). Other benches
were stopped during each run (scroll stack killed before CLIP/OCR).
Raw JSON: `docs/evidence-o8/`.

### CLIP latency (clip_gate, vision-only FP32, `--skip-int8`, no torch golden — numerics already proven in §1)

| run                  | n   | mean    | p50     | p95     | max     | loadavg₁ before→after         |
| -------------------- | --- | ------- | ------- | ------- | ------- | ----------------------------- |
| contended run 1 (§1) | 32  | 0.89 s  | 0.80 s  | 1.49 s  | —       | 5–10 (session)                |
| contended run 2 (§1) | 32  | 0.93 s  | 0.86 s  | 2.04 s  | —       | 5–10 (session)                |
| #43 clip_gate        | 32  | 0.199 s | 0.167 s | 0.373 s | 0.383 s | 2.61→3.06 (wrapper 1.99→3.06) |
| #43 ≥200 run         | 224 | 0.210 s | 0.156 s | 0.401 s | 1.284 s | 2.54→3.32                     |

#43 clip_gate details: finite **true**, shape [32,512], per-dim
variance mean 5.50e-4 / min 3.93e-5, deterministic-repeat cosine min
1.0, caption-group top-1 32/32 (same as §1). The ≥200 run used 224
distinct generated 512×512 PNGs (deterministic scratch patterns):
thumb512 derivatives from the drained #43 corpus numbered **0**
(see `docs/evidence-v1-exit.md` #43 addendum — synthetic audit files
are undecodable), so generated 512px inputs were substituted;
success 224, failures 0, NaN/Inf embeddings 0, wall 48.8 s.

**Verdict: PASS** — completes, p50 ~0.16 s ≤ contended 0.80–0.86 s
(~5× faster); no failures/NaN. Idle 10k backfill ETA at mean
≈ 0.55–0.58 h (recorded only; no product ETA promised).

### RapidOCR (ocr_gate, 60 images, both resolutions)

| run                            | mean          | p50           | p95             | reads                  |
| ------------------------------ | ------------- | ------------- | --------------- | ---------------------- |
| contended @1024 (§3, runs 1–2) | 5.16 / 4.93 s | 4.17 / 4.61 s | 11.32 / 10.89 s | 60/60                  |
| #43 @1024                      | 1.729 s       | 1.592 s       | 2.397 s         | 60/60, mean 7.98 boxes |
| contended native 1080p (§3)    | 7.08 / 6.30 s | 6.87 / 6.33 s | 10.74 / 9.45 s  | 60/60                  |
| #43 native 1080p               | 2.493 s       | 2.264 s       | 4.517 s         | 60/60, mean 7.98 boxes |

#43 loadavg₁ 3.13→3.23 (in-harness start/end agree). Images/min
@1024: 34.7 (10k ETA at mean 4.80 h); native: 24.1 (6.93 h).

**Verdict: PASS** — completes at both resolutions, reads correctly,
idle/near-idle latencies ≤ contended bounds at both resolutions
(~3× faster p50). Phase-0 decision inputs unchanged (1024 intended
working resolution; FP32 CLIP; no INT8).
