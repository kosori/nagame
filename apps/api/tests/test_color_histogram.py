"""Color histogram seam (#27): 2% bin drop + bins-level k-means palette.

Pure-function goldens run without a DB; backfill tests use the real
Postgres + temporary library harness (see conftest). Expected palette
hexes/deltas come from the source colors, not from re-running the code
under test.
"""

import json
import math
import random
import time
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import Engine, select, text

from nagame.color import (
    HISTOGRAM_MAX_BINS,
    MIN_BIN_WEIGHT,
    filter_histogram_bins,
    kmeans_palette,
)


def _bin(light: float, a_val: float, b_val: float, w: float) -> dict:
    """One OKLab histogram bin as stored in sidecars/DB."""
    return {"l": light, "a": a_val, "b": b_val, "w": w}


def _delta_oklab(hex_a: str, hex_b: str) -> float:
    """OKLab distance between two #rrggbb colors (independent conversion)."""
    from nagame.preview_child import _srgb_to_oklab

    def _lab(hex_color: str) -> tuple[float, float, float]:
        """#rrggbb -> OKLab via the pre-existing child conversion."""
        return _srgb_to_oklab(
            int(hex_color[1:3], 16), int(hex_color[3:5], 16), int(hex_color[5:7], 16)
        )

    la, lb = _lab(hex_a), _lab(hex_b)
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(la, lb, strict=True)))


# --- 2% filter (pure) ---


def test_filter_drops_sub_two_percent_bins_weights_unnormalized() -> None:
    """Bins w<0.02 drop; surviving weights are kept verbatim (no renormalize)."""
    bins = [
        _bin(0.6, 0.1, 0.1, 0.5),
        _bin(0.5, -0.1, 0.2, 0.019999),
        _bin(0.4, 0.0, -0.1, 0.001),
        _bin(0.7, 0.2, -0.2, 0.02),
        _bin(0.3, -0.2, -0.2, 0.48),
    ]
    filtered = filter_histogram_bins(bins)
    assert [b["w"] for b in filtered] == [0.5, 0.48, 0.02]  # heaviest first, verbatim
    assert sum(b["w"] for b in filtered) == pytest.approx(1.0)


def test_filter_keeps_top8_when_two_percent_filter_would_empty() -> None:
    """Noisy photo (every bin <2%): fallback keeps the 8 heaviest bins.

    Documented deviation (ADR 0003 addendum): pure 2% drop would store an
    empty histogram; the guard keeps top-8 by weight, ties by (l, a, b).
    """
    bins = [_bin(i / 100, 0.0, 0.0, 0.01) for i in range(100)]
    bins[50]["w"] = 0.015  # heaviest, still below the 2% line
    kept = filter_histogram_bins(bins)
    assert len(kept) == 8
    assert kept[0]["w"] == 0.015
    assert [b["l"] for b in kept[1:]] == [i / 100 for i in range(7)]


def test_filter_caps_at_512_after_dropping() -> None:
    """612 bins >=2%: cap keeps the 512 heaviest (filter runs before cap)."""
    bins = [_bin(0.5, i / 1000 - 0.3, 0.0, 0.02 + i * 0.0001) for i in range(612)]
    kept = filter_histogram_bins(bins)
    assert len(kept) == HISTOGRAM_MAX_BINS
    assert all(b["w"] >= MIN_BIN_WEIGHT for b in kept)
    assert kept[0]["w"] > kept[-1]["w"]


def test_filter_empty_input_stays_empty() -> None:
    """No bins in -> no bins out (fallback never invents bins)."""
    assert filter_histogram_bins([]) == []
    assert kmeans_palette([]) == []


# --- k-means palette over bins (pure) ---


def test_kmeans_solid_color_single_cluster_exact() -> None:
    """One bin -> one swatch at that color (delta from source < 0.02)."""
    from nagame.color import srgb_to_oklab

    lab = srgb_to_oklab(200, 30, 30)
    palette = kmeans_palette([_bin(lab[0], lab[1], lab[2], 1.0)])
    assert len(palette) == 1
    assert _delta_oklab(palette[0], "#c81e1e") < 0.02


def test_kmeans_two_colors_ordered_by_cluster_weight() -> None:
    """70/30 red/blue bins -> both hues present, red (heavier) first."""
    from nagame.color import srgb_to_oklab

    red = srgb_to_oklab(220, 30, 30)
    blue = srgb_to_oklab(30, 30, 220)
    palette = kmeans_palette(
        [_bin(*blue, 0.3), _bin(*red, 0.7)]  # input order must not matter
    )
    assert len(palette) == 2
    assert _delta_oklab(palette[0], "#dc1e1e") < 0.02
    assert _delta_oklab(palette[1], "#1e1edc") < 0.02


def test_kmeans_deterministic_across_runs_and_shuffled_input() -> None:
    """Same bins -> byte-identical palette JSON over 3 runs and shuffles."""
    bins = [
        _bin(
            0.2 + (i % 7) * 0.09,
            ((i * 37) % 11 - 5) * 0.07,
            ((i * 53) % 13 - 6) * 0.06,
            0.02 + (i % 5) * 0.01,
        )
        for i in range(80)
    ]
    first = json.dumps(kmeans_palette(bins))
    for _ in range(2):
        assert json.dumps(kmeans_palette(bins)) == first
    for seed in (1, 2, 3):
        shuffled = list(bins)
        random.Random(seed).shuffle(shuffled)
        assert json.dumps(kmeans_palette(shuffled)) == first


def test_kmeans_caps_palette_at_eight_and_skips_empty_bins() -> None:
    """Many distinct bins -> at most 8 swatches; zero-weight bins ignored."""
    bins = [
        _bin(i / 20, ((i * 29) % 9 - 4) * 0.08, ((i * 41) % 9 - 4) * 0.08, 0.05) for i in range(60)
    ]
    bins.append(_bin(0.99, 0.39, 0.39, 0.0))
    palette = kmeans_palette(bins)
    assert 1 <= len(palette) <= 8
    assert all(len(c) == 7 and c.startswith("#") for c in palette)


# --- child histogram: filter + palette over real pixels ---


def test_child_histogram_drops_tiny_bins_and_derives_kmeans_palette() -> None:
    """90% red + 10 x 1% stripes: stripes drop (<2%), palette is the red."""
    from nagame.preview_child import _color_histogram

    img = Image.new("RGB", (100, 100), (220, 30, 30))
    for i in range(10):  # 1px-wide columns on the right edge = 1% mass each
        img.putpixel((90 + i, 50), (30, 30, 220))
    for y in range(100):
        for i in range(10):
            img.putpixel((90 + i, y), (30 + i * 20, 30, 220 - i * 20))
    bins, palette = _color_histogram(img)
    assert bins and all(b["w"] >= MIN_BIN_WEIGHT for b in bins)
    assert len(palette) == 1
    assert _delta_oklab(palette[0], "#dc1e1e") < 0.02


def test_child_histogram_two_color_70_30_both_hues_weight_ordered() -> None:
    """70% red / 30% blue image -> palette[0] red, palette[1] blue."""
    from nagame.preview_child import _color_histogram

    img = Image.new("RGB", (100, 100), (220, 30, 30))
    img.paste(Image.new("RGB", (30, 100), (30, 30, 220)), (70, 0))
    bins, palette = _color_histogram(img)
    assert len(palette) == 2
    assert _delta_oklab(palette[0], "#dc1e1e") < 0.02
    assert _delta_oklab(palette[1], "#1e1edc") < 0.02
    assert bins[0]["w"] > bins[1]["w"]


def test_child_histogram_noisy_rainbow_fallback_nonempty() -> None:
    """Per-pixel rainbow noise: every bin <2% -> top-8 fallback, palette kept."""
    from nagame.preview_child import _color_histogram

    img = Image.new("RGB", (64, 64))
    for y in range(64):
        for x in range(64):
            img.putpixel(
                (x, y), ((x * 37 + y * 11) % 256, (x * 17 + y * 29) % 256, (x * 7 + y * 41) % 256)
            )
    bins, palette = _color_histogram(img)
    assert 1 <= len(bins) <= 8
    assert palette


# --- backfill: sidecar-only recompute (#27) ---


@pytest.fixture(autouse=True)
def _clean_db(migrated_engine: Engine):
    """Truncate items/jobs between backfill tests."""
    with migrated_engine.begin() as conn:
        conn.execute(text("TRUNCATE jobs, items RESTART IDENTITY CASCADE"))
    yield


def _make_item(
    engine: Engine,
    library: Path,
    tmp_path: Path,
    name: str,
    color: tuple[int, int, int] = (220, 30, 30),
) -> str:
    """Ingest + preview-drain one JPEG of `color`; return its Item id."""
    from datetime import UTC, datetime

    from nagame.ingest import execute_import
    from nagame.jobs import process_next
    from nagame.preview import make_preview_handler
    from nagame.tables import items

    src = tmp_path / f"{name}.jpg"
    img = Image.new("RGB", (400, 300), color)
    img.paste(Image.new("RGB", (100, 75), (30, 30, 220)), (0, 0))
    img.save(src, quality=90)
    execute_import(src, library, engine)
    with engine.connect() as conn:
        item_id = str(
            conn.execute(select(items.c.id).order_by(items.c.id.desc()).limit(1)).scalar_one()
        )
    handler = make_preview_handler(engine, library)
    now = datetime.now(UTC)
    record = None
    for _ in range(6):
        record = process_next(
            engine,
            "light",
            "backfill-test",
            handlers={"preview": handler},
            now=now,
            backoff_base_seconds=0.01,
        )
        assert record is not None, "preview job was not claimable"
        if record.state == "done" or record.run_after is None:
            break
        now = record.run_after
    assert record is not None and record.state == "done", record
    return item_id


def _item_dir(engine: Engine, library: Path, item_id: str) -> Path:
    """Item dir for one DB item."""
    from nagame.store import item_dir_for
    from nagame.tables import items

    with engine.connect() as conn:
        sha = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).scalar_one()
    return item_dir_for(library, str(sha), item_id)


def _meta_seq(engine: Engine, item_id: str) -> int:
    """Current DB meta_seq for one Item."""
    from nagame.tables import items

    with engine.connect() as conn:
        return int(conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar_one())


def _make_stale(engine: Engine, item_dir: Path, item_id: str) -> dict:
    """Rewrite sidecar+DB+meta+preview.json to a pre-fix histogram state."""
    from nagame.color import srgb_to_oklab
    from nagame.store import atomic_write_json
    from nagame.tables import item_color_histograms

    def _rounded(rgb: tuple[int, int, int], w: float) -> dict:
        """Stored bin for one sRGB color at weight w."""
        lab = srgb_to_oklab(*rgb)
        return {"l": round(lab[0], 4), "a": round(lab[1], 4), "b": round(lab[2], 4), "w": w}

    stale_bins = [
        _rounded((220, 30, 30), 0.7),
        _rounded((30, 30, 220), 0.29),
        _rounded((30, 220, 30), 0.005),
        _rounded((220, 220, 30), 0.005),
    ]
    stale_palette = ["#123456"]
    atomic_write_json(
        item_dir / "ai" / "color_histogram.json",
        {"bins": stale_bins, "palette": stale_palette},
    )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM item_color_histograms WHERE item_id = :i"), {"i": item_id})
        conn.execute(
            text("INSERT INTO item_color_histograms (item_id, bins, palette) VALUES (:i, :b, :p)"),
            {"i": item_id, "b": json.dumps(stale_bins), "p": json.dumps(stale_palette)},
        )
    _ = item_color_histograms
    meta = json.loads((item_dir / "meta.json").read_text())
    meta["media"]["preview"]["palette"] = stale_palette
    (item_dir / "meta.json").write_text(json.dumps(meta))
    preview = json.loads((item_dir / "preview.json").read_text())
    preview["palette"] = stale_palette
    preview["color_histogram"] = stale_bins
    (item_dir / "preview.json").write_text(json.dumps(preview))
    return {"bins": stale_bins, "palette": stale_palette}


def _db_histogram(engine: Engine, item_id: str) -> tuple[list, list]:
    """(bins, palette) from the DB projection row."""
    with engine.connect() as conn:
        row = conn.execute(
            select(text("bins"), text("palette")).select_from(
                text("item_color_histograms WHERE item_id = :i")
            ),
            {"i": item_id},
        ).first()
    assert row is not None
    return list(row.bins), list(row.palette)


def test_backfill_recomputes_from_sidecar_and_is_idempotent(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Stale sidecar -> filtered bins + k-means palette everywhere; 2nd run no-op."""
    from nagame.preview import backfill_histograms

    item_id = _make_item(migrated_engine, library_path, tmp_path, "stale")
    item_dir = _item_dir(migrated_engine, library_path, item_id)
    _make_stale(migrated_engine, item_dir, item_id)
    seq_before = _meta_seq(migrated_engine, item_id)

    result = backfill_histograms(migrated_engine, library_path, item_id=item_id)
    assert result.errors == []
    assert (result.scanned, result.updated, result.unchanged) == (1, 1, 0)
    assert result.bins_dropped == 2

    ai_data = json.loads((item_dir / "ai" / "color_histogram.json").read_text())
    assert [b["w"] for b in ai_data["bins"]] == [0.7, 0.29]  # 2% drop, unnormalized
    palette = ai_data["palette"]
    assert _delta_oklab(palette[0], "#dc1e1e") < 0.02
    assert _delta_oklab(palette[1], "#1e1edc") < 0.02
    db_bins, db_palette = _db_histogram(migrated_engine, item_id)
    assert db_bins == ai_data["bins"] and db_palette == palette
    meta = json.loads((item_dir / "meta.json").read_text())
    assert meta["media"]["preview"]["palette"] == palette
    preview = json.loads((item_dir / "preview.json").read_text())
    assert preview["palette"] == palette and preview["color_histogram"] == ai_data["bins"]
    assert _meta_seq(migrated_engine, item_id) == seq_before + 1  # palette changed

    second = backfill_histograms(migrated_engine, library_path, item_id=item_id)
    assert (second.scanned, second.updated, second.unchanged) == (1, 0, 1)
    assert _meta_seq(migrated_engine, item_id) == seq_before + 1  # idempotent: no bump


def test_backfill_skips_items_without_sidecar_and_honors_limit(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """No sidecar -> reported skipped (DB bins are never the source). Limit caps scan."""
    from nagame.preview import backfill_histograms

    first_id = _make_item(migrated_engine, library_path, tmp_path, "one")
    first_dir = _item_dir(migrated_engine, library_path, first_id)
    _make_stale(migrated_engine, first_dir, first_id)
    second_id = _make_item(migrated_engine, library_path, tmp_path, "two", (30, 220, 30))
    second_dir = _item_dir(migrated_engine, library_path, second_id)
    _make_stale(migrated_engine, second_dir, second_id)
    (second_dir / "ai" / "color_histogram.json").unlink()

    limited = backfill_histograms(migrated_engine, library_path, limit=1)
    assert limited.scanned == 1 and limited.updated == 1

    rest = backfill_histograms(migrated_engine, library_path)
    assert rest.skipped_no_sidecar == 1 and rest.updated == 0 and rest.errors == []


def test_backfill_cli_verb_and_unknown_item(
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`nagame backfill-histograms --item-id` prints JSON counts; unknown id exits 1."""
    from nagame.cli import main as cli_main

    item_id = _make_item(migrated_engine, library_path, tmp_path, "cli")
    item_dir = _item_dir(migrated_engine, library_path, item_id)
    _make_stale(migrated_engine, item_dir, item_id)
    monkeypatch.setenv("DATABASE_URL", migrated_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARY_PATH", str(library_path))

    assert cli_main(["backfill-histograms", "--item-id", item_id]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["updated"] == 1 and payload["errors"] == []

    assert cli_main(["backfill-histograms", "--item-id", "01NOPEITEMID000000000000"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["updated"] == 0 and payload["errors"]


def test_rebuild_repopulates_palette_from_backfilled_sidecar(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Rebuild-from-files restores the backfilled palette into the projection."""
    from nagame.ingest import rebuild_index
    from nagame.preview import backfill_histograms

    item_id = _make_item(migrated_engine, library_path, tmp_path, "rebuild")
    item_dir = _item_dir(migrated_engine, library_path, item_id)
    _make_stale(migrated_engine, item_dir, item_id)
    assert backfill_histograms(migrated_engine, library_path, item_id=item_id).updated == 1
    sidecar_palette = json.loads((item_dir / "ai" / "color_histogram.json").read_text())["palette"]

    result = rebuild_index(library_path, engine=migrated_engine)
    assert result.errors == []
    _bins, db_palette = _db_histogram(migrated_engine, item_id)
    assert db_palette == sidecar_palette


# --- perf probe (gated: RUN_COLOR_PERF=1, loose bound) ---


@pytest.mark.slow
def test_kmeans_perf_probe_100_images() -> None:
    """100 mass-conserving 512-bin histograms: p95 added time <=250ms asserted.

    Target is <=100ms p95 per image (bins-level, never pixels); the asserted
    bound is loose so CI jitter cannot flake it. Probe bins mirror real
    child input: weights sum <=1, so after the 2% filter at most ~50 bins
    survive (45 kept + 467 tiny here = 512 pre-filter). Gated like scale.
    """
    import os

    if os.environ.get("RUN_COLOR_PERF") != "1":
        pytest.skip("RUN_COLOR_PERF=1 required for the color perf probe")
    rng = random.Random(42)

    def _histogram() -> list[dict]:
        """One realistic histogram: 45 bins >=2% (sum ~0.92) + 467 tiny bins."""
        raw = [rng.random() for _ in range(45)]
        total = sum(raw)
        bins = [
            _bin(
                rng.uniform(0, 1),
                rng.uniform(-0.4, 0.4),
                rng.uniform(-0.4, 0.4),
                0.02 + r / total * 0.02,
            )
            for r in raw
        ]
        bins += [
            _bin(rng.uniform(0, 1), rng.uniform(-0.4, 0.4), rng.uniform(-0.4, 0.4), 0.0001)
            for _ in range(HISTOGRAM_MAX_BINS - 45)
        ]
        return bins

    histograms = [_histogram() for _ in range(100)]
    samples_ms: list[float] = []
    for bins in histograms:
        start = time.perf_counter()
        assert kmeans_palette(filter_histogram_bins(bins))
        samples_ms.append((time.perf_counter() - start) * 1000)
    samples_ms.sort()
    p95 = samples_ms[int(0.95 * len(samples_ms)) - 1]
    print(
        f"\nkmeans perf 100x512: p50={samples_ms[50]:.1f}ms"
        f" p95={p95:.1f}ms max={samples_ms[-1]:.1f}ms"
    )
    assert p95 <= 250.0
