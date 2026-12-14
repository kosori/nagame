-- pgvector Phase-0 gate: 50k x halfvec(512) exact scan + HNSW build.
-- Run inside the evidence container:
--   docker exec -i nagame-evidence-pg psql -U postgres -d nagame_evidence \
--     -v ON_ERROR_STOP=1 < scripts/evidence/pgvector_gate.sql
-- bucket = id % 100, so bucket=42 is a 1% filtered subset, bucket<10 is 10%.

\timing on
CREATE EXTENSION IF NOT EXISTS vector;
DROP TABLE IF EXISTS items;
DROP TABLE IF EXISTS runs;

CREATE TABLE items (
  id int PRIMARY KEY,
  bucket int NOT NULL,
  emb halfvec(512) NOT NULL
);

-- Deterministic per-row generation: a sin-hash of (row, dim) in [-1, 1).
-- (random() in an uncorrelated subquery would be evaluated once and
-- stamp every row with the same vector; referencing i makes it per-row.)
INSERT INTO items (id, bucket, emb)
SELECT i,
       i % 100,
       (SELECT array_agg(2 * abs(sin(i * 127.1 + g * 311.7) * 43758.5453
                                 - floor(sin(i * 127.1 + g * 311.7) * 43758.5453)) - 1)::halfvec(512)
        FROM generate_series(1, 512) AS g)
FROM generate_series(1, 50000) AS i;
ANALYZE items;
SELECT count(*) AS rows_loaded,
       pg_size_pretty(pg_relation_size('items')) AS table_size
FROM items;
SELECT count(DISTINCT emb) AS distinct_emb_in_first_1000 FROM (SELECT emb FROM items LIMIT 1000) s;

CREATE TABLE runs (shape text, ms double precision);

-- Fixed probe vector: the normalized embedding of row 4242 if present,
-- else any row. Use a literal probe derived from row 1 for determinism.
DO $$
DECLARE
  probe halfvec(512);
  shape text;
  filt int;
  t0 timestamptz := clock_timestamp();
  t1 timestamptz;
  i int;
BEGIN
  SELECT emb INTO probe FROM items WHERE id = 4242;
  FOR shape, filt IN VALUES ('exact-unfiltered', -1), ('exact-filtered-1pct', 42), ('exact-filtered-10pct', -2)
  LOOP
    FOR i IN 1 .. 25 LOOP
      t0 := clock_timestamp();
      IF filt = -1 THEN
        PERFORM id FROM items ORDER BY emb <=> probe LIMIT 10;
      ELSIF filt = -2 THEN
        PERFORM id FROM items WHERE bucket < 10 ORDER BY emb <=> probe LIMIT 10;
      ELSE
        PERFORM id FROM items WHERE bucket = filt ORDER BY emb <=> probe LIMIT 10;
      END IF;
      t1 := clock_timestamp();
      INSERT INTO runs VALUES (shape, extract(epoch FROM (t1 - t0)) * 1000);
    END LOOP;
  END LOOP;
END $$;

SELECT 'exact-scan' AS phase, shape,
       count(*) AS n,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY ms)::numeric, 2) AS p50_ms,
       round(percentile_cont(0.95) WITHIN GROUP (ORDER BY ms)::numeric, 2) AS p95_ms,
       round(min(ms)::numeric, 2) AS min_ms,
       round(max(ms)::numeric, 2) AS max_ms
FROM runs GROUP BY shape ORDER BY shape;

-- HNSW build at m=16, ef_construction=64 (pgvector 0.8.7 option name;
-- timed by the \timing output). maintenance_work_mem matches the
-- compose tuning (512MB) so the graph build does not spill early.
SET maintenance_work_mem = '512MB';
\timing on
CREATE INDEX items_emb_hnsw ON items USING hnsw (emb halfvec_cosine_ops)
  WITH (m = 16, ef_construction = 64);
SELECT pg_size_pretty(pg_relation_size('items_emb_hnsw')) AS hnsw_index_size;

TRUNCATE runs;
DO $$
DECLARE
  probe halfvec(512);
  t0 timestamptz := clock_timestamp();
  t1 timestamptz;
  i int;
BEGIN
  SELECT emb INTO probe FROM items WHERE id = 4242;
  -- Unfiltered HNSW.
  FOR i IN 1 .. 25 LOOP
    t0 := clock_timestamp();
    PERFORM id FROM items ORDER BY emb <=> probe LIMIT 10;
    t1 := clock_timestamp();
    INSERT INTO runs VALUES ('hnsw-unfiltered', extract(epoch FROM (t1 - t0)) * 1000);
  END LOOP;
  -- Filtered HNSW needs iterative scan to reach LIMIT under a predicate;
  -- relaxed_order keeps approximate ordering honest about re-ranking.
  PERFORM set_config('hnsw.iterative_scan', 'relaxed_order', false);
  PERFORM set_config('hnsw.max_scan_tuples', '20000', false);
  PERFORM set_config('hnsw.ef_search', '64', false);
  FOR i IN 1 .. 25 LOOP
    t0 := clock_timestamp();
    PERFORM id FROM items WHERE bucket = 42 ORDER BY emb <=> probe LIMIT 10;
    t1 := clock_timestamp();
    INSERT INTO runs VALUES ('hnsw-filtered-1pct-iterative', extract(epoch FROM (t1 - t0)) * 1000);
  END LOOP;
  FOR i IN 1 .. 25 LOOP
    t0 := clock_timestamp();
    PERFORM id FROM items WHERE bucket < 10 ORDER BY emb <=> probe LIMIT 10;
    t1 := clock_timestamp();
    INSERT INTO runs VALUES ('hnsw-filtered-10pct-iterative', extract(epoch FROM (t1 - t0)) * 1000);
  END LOOP;
END $$;

SELECT 'hnsw' AS phase, shape,
       count(*) AS n,
       round(percentile_cont(0.5) WITHIN GROUP (ORDER BY ms)::numeric, 2) AS p50_ms,
       round(percentile_cont(0.95) WITHIN GROUP (ORDER BY ms)::numeric, 2) AS p95_ms,
       round(min(ms)::numeric, 2) AS min_ms,
       round(max(ms)::numeric, 2) AS max_ms
FROM runs GROUP BY shape ORDER BY shape;

-- Recall spot-check: exact top-10 (index scans off) vs HNSW top-10 overlap.
DROP TABLE IF EXISTS exact_top10;
CREATE TEMP TABLE exact_top10 (id int);
SET enable_indexscan = off;
SET enable_bitmapscan = off;
INSERT INTO exact_top10
SELECT id FROM items ORDER BY emb <=> (SELECT emb FROM items WHERE id = 4242) LIMIT 10;
SET enable_indexscan = on;
SET enable_bitmapscan = on;
SELECT count(*) FILTER (
         WHERE a.id IN (SELECT id FROM exact_top10)
       ) AS hnsw_top10_overlap_of_10
FROM (SELECT id FROM items
      ORDER BY emb <=> (SELECT emb FROM items WHERE id = 4242) LIMIT 10) a;
