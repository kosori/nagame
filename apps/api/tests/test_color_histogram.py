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


def _bin(l: float, a: float, b: float, w: float) -> dict:
    """One OKLab histogram bin as stored in sidecars/DB."""
    return {"l": l, "a": a, "b": b, "w": w}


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
        _bin(0.2 + (i % 7) * 0.09, ((i * 37) % 11 - 5) * 0.07, ((i * 53) % 13 - 6) * 0.06, 0.02 + (i % 5) * 0.01)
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
    bins = [_bin(i / 20, ((i * 29) % 9 - 4) * 0.08, ((i * 41) % 9 - 4) * 0.08, 0.05) for i in range(60)]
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
            img.putpixel((x, y), ((x * 37 + y * 11) % 256, (x * 17 + y * 29) % 256, (x * 7 + y * 41) % 256))
    bins, palette = _color_histogram(img)
    assert 1 <= len(bins) <= 8
    assert palette


# --- perf probe (gated: RUN_COLOR_PERF=1, loose bound) ---


@pytest.mark.slow
def test_kmeans_perf_probe_100_images() -> None:
    """100 synthetic 512-bin histograms: p95 added time per image <=250ms.

    Target is <=100ms p95 (bins-level, never pixels); the asserted bound is
    loose so CI jitter cannot flake it. Gated like the scale gate.
    """
    import os

    if os.environ.get("RUN_COLOR_PERF") != "1":
        pytest.skip("RUN_COLOR_PERF=1 required for the color perf probe")
    rng = random.Random(42)
    histograms = [
        [
            _bin(rng.uniform(0, 1), rng.uniform(-0.4, 0.4), rng.uniform(-0.4, 0.4), rng.uniform(0.02, 0.05))
            for _ in range(HISTOGRAM_MAX_BINS)
        ]
        for _ in range(100)
    ]
    samples_ms: list[float] = []
    for bins in histograms:
        start = time.perf_counter()
        assert kmeans_palette(filter_histogram_bins(bins))
        samples_ms.append((time.perf_counter() - start) * 1000)
    samples_ms.sort()
    p95 = samples_ms[int(0.95 * len(samples_ms)) - 1]
    print(f"\nkmeans perf over 100x512 bins: p50={samples_ms[50]:.1f}ms p95={p95:.1f}ms max={samples_ms[-1]:.1f}ms")
    assert p95 <= 250.0
