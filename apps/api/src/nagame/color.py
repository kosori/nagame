"""OKLab color math shared by the preview child and histogram backfill (#27).

Pure stdlib (no numpy/sklearn): sparse histogram bins (mean Lab + weight)
are filtered at the 2% line and a palette-8 is derived by deterministic
weighted k-means over the bins themselves (never over pixels).
"""

import math
from collections.abc import Mapping, Sequence
from typing import Any

MIN_BIN_WEIGHT = 0.02  # spec: bins below 2% mass are dropped before the cap
HISTOGRAM_MAX_BINS = 512
FALLBACK_TOP_BINS = 8  # noisy-photo guard when the 2% filter would empty the set
PALETTE_MAX_COLORS = 8

KMEANS_MAX_ITERS = 20
KMEANS_TOLERANCE = 1e-4

_Point = tuple[float, float, float, float]  # (l, a, b, w)


def srgb_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
    """sRGB byte triple -> OKLab (L, a, b) via linear RGB + cube roots."""

    def _lin(v: int) -> float:
        """One sRGB channel linearized."""
        c = v / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    lr, lg, lb = _lin(r), _lin(g), _lin(b)
    l_ = 0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb
    m_ = 0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb
    s_ = 0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb
    l_c, m_c, s_c = l_ ** (1 / 3), m_ ** (1 / 3), s_ ** (1 / 3)
    return (
        0.2104542553 * l_c + 0.7936177850 * m_c - 0.0040720468 * s_c,
        1.9779984951 * l_c - 2.4285922050 * m_c + 0.4505937099 * s_c,
        0.0259040371 * l_c + 0.7827717662 * m_c - 0.8086757660 * s_c,
    )


def oklab_to_srgb_hex(lab: tuple[float, float, float]) -> str:
    """OKLab (L, a, b) -> #rrggbb sRGB hex (gamut-clipped)."""
    light, a_axis, b_axis = lab
    l_ = light + 0.3963377774 * a_axis + 0.2158037573 * b_axis
    m_ = light - 0.1055613458 * a_axis - 0.0638541728 * b_axis
    s_ = light - 0.0894841775 * a_axis - 1.2914855480 * b_axis
    l_c, m_c, s_c = l_**3, m_**3, s_**3
    rgb = (
        +4.0767416621 * l_c - 3.3077115913 * m_c + 0.2309699292 * s_c,
        -1.2684380046 * l_c + 2.6097574011 * m_c - 0.3413193965 * s_c,
        -0.0041960863 * l_c - 0.7034186147 * m_c + 1.7076147010 * s_c,
    )

    def _enc(v: float) -> int:
        """Linear channel -> gamma-encoded byte, clamped."""
        v = min(1.0, max(0.0, v))
        c = 12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1 / 2.4)) - 0.055
        return round(min(1.0, max(0.0, c)) * 255)

    return f"#{_enc(rgb[0]):02x}{_enc(rgb[1]):02x}{_enc(rgb[2]):02x}"


def _bin_key_sort(bin_: Mapping[str, Any]) -> tuple[float, float, float]:
    """(l, a, b) sort key for one stored bin."""
    return (float(bin_["l"]), float(bin_["a"]), float(bin_["b"]))


def filter_histogram_bins(
    bins: Sequence[Mapping[str, Any]],
    *,
    min_weight: float = MIN_BIN_WEIGHT,
    max_bins: int = HISTOGRAM_MAX_BINS,
    fallback_keep: int = FALLBACK_TOP_BINS,
) -> list[dict[str, Any]]:
    """Drop bins with w < `min_weight`, then cap to the `max_bins` heaviest.

    Weights stay unnormalized (survivors keep their stored values). If the
    2% filter would empty the set (noisy photo: every bin <2%), keep the
    `fallback_keep` heaviest bins instead — documented deviation, ADR 0003
    addendum. Ordering is fully deterministic: weight desc, then (l,a,b).
    """
    items = [{"l": b["l"], "a": b["a"], "b": b["b"], "w": b["w"]} for b in bins]
    kept = [b for b in items if float(b["w"]) >= min_weight]
    if not kept and items:
        kept = sorted(items, key=lambda b: (-float(b["w"]), *_bin_key_sort(b)))[:fallback_keep]
    kept.sort(key=lambda b: (-float(b["w"]), *_bin_key_sort(b)))
    return kept[:max_bins]


def _dist2(p: tuple[float, float, float], q: tuple[float, float, float]) -> float:
    """Squared OKLab distance between two points."""
    return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2


def _points(bins: Sequence[Mapping[str, Any]]) -> list[_Point]:
    """Validated (l, a, b, w) points with w>0, sorted by (l, a, b, w).

    Sorting first is what makes every downstream tie-break independent of
    input/dict order.
    """
    points = [
        (float(b["l"]), float(b["a"]), float(b["b"]), float(b["w"]))
        for b in bins
        if float(b["w"]) > 0
    ]
    points.sort()
    return points


def _init_centers(points: list[_Point], k: int) -> list[tuple[float, float, float]]:
    """Heaviest bin seeds center 0; later centers are farthest-point picks.

    Farthest = largest min squared distance to chosen centers; ties break
    by weight desc, then earliest in the (l,a,b)-sorted order.
    """
    first = points[0]
    for point in points[1:]:
        if point[3] > first[3]:
            first = point
    centers = [first[:3]]
    while len(centers) < k:
        best: _Point | None = None
        best_score: tuple[float, float] | None = None
        for point in points:
            score = (min(_dist2(point[:3], c) for c in centers), point[3])
            if best_score is None or score > best_score:
                best, best_score = point, score
        assert best is not None  # points is non-empty and k>=1
        centers.append(best[:3])
    return centers


def _assign(points: list[_Point], centers: list[tuple[float, float, float]]) -> list[int]:
    """Nearest-center index per point; ties keep the lowest center index."""
    assignments: list[int] = []
    for pl, pa, pb, _w in points:
        cl, ca, cb = centers[0]
        best_index = 0
        best_dist = (pl - cl) ** 2 + (pa - ca) ** 2 + (pb - cb) ** 2
        for index in range(1, len(centers)):
            cl, ca, cb = centers[index]
            dist = (pl - cl) ** 2 + (pa - ca) ** 2 + (pb - cb) ** 2
            if dist < best_dist:
                best_index, best_dist = index, dist
        assignments.append(best_index)
    return assignments


def _update(
    points: list[_Point],
    centers: list[tuple[float, float, float]],
    assignments: list[int],
) -> list[tuple[float, float, float]]:
    """Weighted cluster means; empty clusters reseed to the farthest point."""
    sums = [[0.0, 0.0, 0.0, 0.0] for _ in centers]
    for point, index in zip(points, assignments, strict=True):
        acc = sums[index]
        acc[0] += point[0] * point[3]
        acc[1] += point[1] * point[3]
        acc[2] += point[2] * point[3]
        acc[3] += point[3]
    updated = list(centers)
    for index, acc in enumerate(sums):
        if acc[3] > 0:
            updated[index] = (acc[0] / acc[3], acc[1] / acc[3], acc[2] / acc[3])
        else:
            farthest: _Point | None = None
            farthest_score: tuple[float, float] | None = None
            for point, assigned in zip(points, assignments, strict=True):
                score = (_dist2(point[:3], centers[assigned]), point[3])
                if farthest_score is None or score > farthest_score:
                    farthest, farthest_score = point, score
            if farthest is not None:
                updated[index] = farthest[:3]
    return updated


def kmeans_palette(
    bins: Sequence[Mapping[str, Any]],
    *,
    max_colors: int = PALETTE_MAX_COLORS,
) -> list[str]:
    """Palette-8 from bins via deterministic weighted k-means (Lloyd).

    k = min(max_colors, distinct bin points); init is heaviest-seed +
    farthest-point; at most 20 Lloyd iterations stopping when the largest
    center shift drops below 1e-4; empty clusters reseed to the farthest
    point and are dropped if still empty at the end. Swatches are the
    cluster OKLab centers converted to sRGB hex, ordered by cluster
    weight desc (ties by center (l,a,b)), duplicates removed.
    """
    points = _points(bins)
    if not points or max_colors < 1:
        return []
    distinct = len({p[:3] for p in points})
    k = min(max_colors, distinct)
    centers = _init_centers(points, k)
    for _ in range(KMEANS_MAX_ITERS):
        updated = _update(points, centers, _assign(points, centers))
        shift = max(math.sqrt(_dist2(old, new)) for old, new in zip(centers, updated, strict=True))
        centers = updated
        if shift < KMEANS_TOLERANCE:
            break
    assignments = _assign(points, centers)
    final = _update(points, centers, assignments)
    weights = [0.0] * k
    for point, index in zip(points, assignments, strict=True):
        weights[index] += point[3]
    order = sorted(
        (i for i in range(k) if weights[i] > 0),
        key=lambda i: (-weights[i], final[i]),
    )
    palette: list[str] = []
    for index in order:
        hex_color = oklab_to_srgb_hex(final[index])
        if hex_color not in palette:
            palette.append(hex_color)
    return palette[:max_colors]
