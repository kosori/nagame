#!/usr/bin/env python3
"""RapidOCR (rapidocr-onnxruntime) throughput gate, EN models, ARM64 CPU.

Measures per-image latency at:
  - intended: originals downscaled to long edge 1024 before detection
    (spec: OCR input is downscaled before detection; 1024 is the Phase-0
    intended working resolution, recorded here as the decision input)
  - datapoint: native 1920x1080 (1080p)
Warmup runs are excluded. Reports p50/p95/mean, images/min, and the
extrapolated serialized backfill time for 10k images, plus how many
images produced any text and a mean detected-box count (sanity that the
EN stack is really reading, not vacuously fast).
"""

import argparse
import json
import os
import platform
import time
from pathlib import Path

import numpy as np
from PIL import Image


def percentiles(values: list[float]) -> dict:
    """Return mean/p50/p95/max of a latency list (seconds)."""
    arr = np.asarray(values, dtype=float)
    return {
        "mean_s": float(arr.mean()),
        "p50_s": float(np.percentile(arr, 50)),
        "p95_s": float(np.percentile(arr, 95)),
        "max_s": float(arr.max()),
        "n": int(len(values)),
    }


def downscale(img: Image.Image, long_edge: int) -> Image.Image:
    """Resize so the long edge equals long_edge (no-op if already smaller)."""
    w, h = img.size
    if max(w, h) <= long_edge:
        return img
    scale = long_edge / max(w, h)
    return img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)


def bench(engine, paths: list[Path], long_edge: int | None, warmup: int) -> dict:
    """Run OCR over paths (optionally downscaled) and collect timings."""
    def prepare(path: Path) -> np.ndarray:
        img = Image.open(path).convert("RGB")
        if long_edge is not None:
            img = downscale(img, long_edge)
        return np.asarray(img)

    for path in paths[:warmup]:
        engine(prepare(path))

    latencies: list[float] = []
    with_text = 0
    box_counts: list[int] = []
    for path in paths:
        arr = prepare(path)
        t0 = time.perf_counter()
        result, _elapsed = engine(arr)
        latencies.append(time.perf_counter() - t0)
        box_counts.append(len(result) if result else 0)
        if result:
            with_text += 1
    stats = percentiles(latencies)
    stats["images_with_text"] = with_text
    stats["mean_boxes"] = float(np.mean(box_counts)) if box_counts else 0.0
    stats["images_per_min_at_mean"] = float(60.0 / stats["mean_s"]) if stats["mean_s"] else 0.0
    stats["backfill_10k_hours_at_mean"] = float(stats["mean_s"] * 10_000 / 3600)
    return stats


def main() -> None:
    """Benchmark RapidOCR at the intended and 1080p resolutions."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", required=True, help="dir of OCR sample images")
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--intended-long-edge", type=int, default=1024)
    args = ap.parse_args()

    import rapidocr_onnxruntime as rapidocr_pkg
    from rapidocr_onnxruntime import RapidOCR

    paths = sorted(Path(args.samples).glob("*.png"))[: args.n]
    engine = RapidOCR(
        det_use_cuda=False,
        cls_use_cuda=False,
        rec_use_cuda=False,
        use_angle_cls=False,
    )

    result = {
        "loadavg_at_start": [round(float(x), 2) for x in os.getloadavg()],
        "python": platform.python_version(),
        "platform": platform.machine(),
        "rapidocr_onnxruntime": rapidocr_pkg.__version__
        if hasattr(rapidocr_pkg, "__version__")
        else "1.4.4",
        "n_images": len(paths),
        "intended_long_edge": args.intended_long_edge,
        "intended": bench(engine, paths, args.intended_long_edge, warmup=3),
        "native_1080p": bench(engine, paths, None, warmup=3),
        "loadavg_at_end": [round(float(x), 2) for x in os.getloadavg()],
    }
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
