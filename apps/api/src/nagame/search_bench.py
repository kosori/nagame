"""Synthetic scale fixture + measurement harness for search (#9, gate #16).

Generates a deterministic synthetic projection (folders/tags/Items with
memberships) directly in the DB — no library files, this is a bench
fixture, not ingest — then measures representative search/facet queries
through the same service entry points production uses. The 50k run is a
manual gate (see tests/test_search_scale.py, skipped by default); this
module is what ticket #16 runs on the VPS to record p95 numbers.
"""

import hashlib
import random
import statistics
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, insert, text

from nagame.search import facet_counts, search_items
from nagame.store import new_ulid
from nagame.tables import folders, item_folders, items, tags
from nagame.tables import item_tags as item_tags_table

BENCH_TAGS = 200
BENCH_ROOTS = 10
BENCH_CHILDREN_EACH = 5
_DOMAINS = ["example.com", "shots.example.org", "cdn.designs.net", "photos.example.io"]
_WORDS = ["mountain", "cabin", "desert", "harbor", "studio", "forest", "kitchen", "portrait"]
_EXTS: list[tuple[str, str, str]] = [
    ("jpg", "image/jpeg", "image"),
    ("png", "image/png", "image"),
    ("mp4", "video/mp4", "video"),
    ("pdf", "application/pdf", "pdf"),
    ("svg", "image/svg+xml", "image"),
]


def generate_synthetic(engine: Engine, count: int, *, seed: int = 9) -> dict[str, Any]:
    """Truncate bench tables and insert `count` deterministic synthetic Items."""
    if count < 1:
        raise ValueError("count must be >= 1")
    rng = random.Random(seed)
    folder_ids: list[str] = []
    tag_ids: list[str] = []
    base = datetime(2024, 1, 1, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, item_tags, item_folders, item_ai_state, "
                "embeddings, item_text, jobs, events, items, folders, tags, "
                "tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )
        root_ids: list[str] = []
        for r in range(BENCH_ROOTS):
            root_id = new_ulid()
            root_ids.append(root_id)
            folder_ids.append(root_id)
            conn.execute(
                insert(folders).values(
                    id=root_id, parent_id=None, name=f"Bench{r}", path=f"Bench{r}"
                )
            )
            for c in range(BENCH_CHILDREN_EACH):
                child_id = new_ulid()
                folder_ids.append(child_id)
                conn.execute(
                    insert(folders).values(
                        id=child_id,
                        parent_id=root_id,
                        name=f"Child{c}",
                        path=f"Bench{r}/Child{c}",
                    )
                )
        for t in range(BENCH_TAGS):
            tag_id = new_ulid()
            tag_ids.append(tag_id)
            conn.execute(insert(tags).values(id=tag_id, name=f"tag{t:03d}"))

        item_rows: list[dict[str, Any]] = []
        link_rows: list[dict[str, Any]] = []
        tag_rows: list[dict[str, Any]] = []
        for i in range(count):
            ext, mime, kind = _EXTS[i % len(_EXTS)]
            width = rng.choice([512, 800, 1024, 1280, 1920, 2560])
            height = rng.choice([512, 600, 720, 1080, 1200])
            folder_id = folder_ids[i % len(folder_ids)]
            item_id = new_ulid()
            created = base + timedelta(minutes=i)
            item_rows.append(
                {
                    "id": item_id,
                    "sha256": hashlib.sha256(f"nagame-synthetic-{seed}-{i}".encode()).hexdigest(),
                    "ext": ext,
                    "mime": mime,
                    "size_bytes": rng.randrange(10_000, 12_000_000),
                    "title": f"Synthetic {_WORDS[i % len(_WORDS)]} {i}",
                    "submitted_filename": f"synthetic-{i:06d}.{ext}",
                    "filename_mismatch": False,
                    "width": width if kind != "pdf" else None,
                    "height": height if kind != "pdf" else None,
                    "duration_ms": rng.randrange(5_000, 120_000) if kind == "video" else None,
                    "favorite": i % 17 == 0,
                    "rating": None,
                    "source_url": None,
                    "notes": None,
                    "provenance": [
                        {"origin_url": f"https://{_DOMAINS[i % len(_DOMAINS)]}/item-{i}"}
                    ],
                    "media": {"kind": kind, "previewable": True},
                    "preview_status": "ready",
                    "thumbhash": None,
                    "folder_ids": [folder_id],
                    "created_at": created,
                    "imported_at": created,
                    "taken_at": created - timedelta(days=30) if i % 3 else None,
                    "deleted_at": None,
                    "stack_id": None,
                    "meta_seq": 0,
                }
            )
            link_rows.append({"item_id": item_id, "folder_id": folder_id})
            for offset in (0, 37):
                tag_rows.append(
                    {
                        "item_id": item_id,
                        "tag_id": tag_ids[(i + offset) % len(tag_ids)],
                        "source": "import",
                        "actor": None,
                        "term_at_write": f"tag{(i + offset) % len(tag_ids):03d}",
                    }
                )
            if len(item_rows) >= 5000:
                conn.execute(insert(items), item_rows)
                conn.execute(insert(item_folders), link_rows)
                conn.execute(insert(item_tags_table), tag_rows)
                item_rows, link_rows, tag_rows = [], [], []
        if item_rows:
            conn.execute(insert(items), item_rows)
            conn.execute(insert(item_folders), link_rows)
            conn.execute(insert(item_tags_table), tag_rows)
        # Steady-state planner stats (a live library has them via autovacuum).
        for table in ("items", "item_tags", "item_folders", "folders", "tags"):
            conn.execute(text(f"ANALYZE {table}"))
    return {
        "count": count,
        "folders": len(folder_ids),
        "tags": len(tag_ids),
        "roots": root_ids,
    }


def _p95(values_ms: list[float]) -> float:
    """95th percentile (nearest-rank) of millisecond timings."""
    ordered = sorted(values_ms)
    index = min(len(ordered) - 1, int(len(ordered) * 0.95))
    return ordered[index]


def _time_runs(fn: Any, reps: int, warmup: int = 2) -> dict[str, Any]:
    """Run `fn` `warmup` times untimed, then time `reps` steady-state runs.

    Warmup timings are recorded under `warmup_ms` (cold values reported,
    never hidden) but excluded from median/p95/max, which are steady-state.
    """
    warmup_runs: list[float] = []
    for _ in range(warmup):
        start = time.perf_counter()
        fn()
        warmup_runs.append((time.perf_counter() - start) * 1000)
    runs: list[float] = []
    for _ in range(reps):
        start = time.perf_counter()
        fn()
        runs.append((time.perf_counter() - start) * 1000)
    return {
        "median_ms": round(statistics.median(runs), 2),
        "p95_ms": round(_p95(runs), 2),
        "max_ms": round(max(runs), 2),
        "runs_ms": [round(r, 2) for r in runs],
        "warmup_ms": [round(r, 2) for r in warmup_runs],
    }


def _ast(all_=None, scope=None) -> dict[str, Any]:
    """Minimal canonical AST for bench queries."""
    return {
        "schema_version": 1,
        "scope": scope or {"kind": "library"},
        "all": all_ or [],
        "any": [],
        "none": [],
    }


def measure(
    engine: Engine, stats: dict[str, Any], *, reps: int = 5, warmup: int = 2
) -> dict[str, Any]:
    """Measure representative queries (search, keyword, tags, subtree, facets).

    Each query kind gets `warmup` untimed reps first; its p95/median/max
    are steady-state, with cold `warmup_ms` reported alongside.
    """
    root_id = stats["roots"][0]

    def first_page(ast: dict[str, Any]) -> None:
        """Run one search page (discard result)."""
        search_items(engine, ast, limit=50)

    def second_page() -> None:
        """Run page 2 of an unfiltered keyset walk."""
        first = search_items(engine, _ast(), limit=50)
        assert first.next_cursor
        search_items(engine, _ast(), limit=50, cursor=first.next_cursor)

    def facets() -> None:
        """Run facet counts for a typical filtered AST."""
        facet_counts(
            engine,
            _ast(
                all_=[
                    {"field": "type", "op": "is", "value": "image"},
                    {"field": "tags", "op": "any", "value": ["tag007"]},
                ]
            ),
        )

    queries: dict[str, Any] = {
        "library_page": lambda: first_page(_ast()),
        "second_page": second_page,
        "keyword": lambda: first_page(
            _ast(all_=[{"field": "keyword", "op": "contains", "value": "synthetic mountain"}])
        ),
        "keyword_substring": lambda: first_page(
            _ast(all_=[{"field": "keyword", "op": "contains", "value": "ynthetic-0042"}])
        ),
        "tags_any": lambda: first_page(
            _ast(all_=[{"field": "tags", "op": "any", "value": ["tag007"]}])
        ),
        "tags_all": lambda: first_page(
            _ast(all_=[{"field": "tags", "op": "all", "value": ["tag007", "tag044"]}])
        ),
        "faceted_type_dims": lambda: first_page(
            _ast(
                all_=[
                    {"field": "type", "op": "is", "value": "image"},
                    {"field": "dims_w", "op": "gte", "value": 1280},
                    {"field": "shape", "op": "is", "value": "landscape"},
                ]
            )
        ),
        "subtree_scope": lambda: first_page(_ast(scope={"kind": "subtree", "folder_id": root_id})),
        "facets": facets,
    }
    return {
        "count": stats["count"],
        "reps": reps,
        "warmup": warmup,
        "slo_p95_ms": 300,
        "queries": {name: _time_runs(fn, reps, warmup=warmup) for name, fn in queries.items()},
    }
