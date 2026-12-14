#!/usr/bin/env python3
"""Generate deterministic sample corpora for the Phase-0 evidence gates.

Outputs (under --out):
  clip/            32 patterned images + captions.json (id -> caption)
  ocr/             60 text images at 1920x1080 (gates downscale from these)
  big50mp.jpg      ~50MP progressive JPEG built from a smooth gradient
  corrupt.jpg      truncated/garbage JPEG bytes
  huge.pdf         30-page PDF, 3000px-long-edge pages (#21 containment case)

Deterministic: every pattern derives from its index / a fixed-seed RNG.
"""

import argparse
import json
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# Captions are per pattern-kind (clip_image kind = idx % 8), so each
# caption is literally true of its 4 images. Retrieval sanity in the
# CLIP gate is therefore measured as caption-group top-1, not exact index.
CAPTIONS = [
    "a colored shape on a white background",
    "horizontal stripes of many colors",
    "a smooth gradient that goes from dark to bright",
    "a black and white checkerboard pattern",
    "random colorful noise texture",
    "colorful circles on a dark background",
    "a background split into two colored halves",
    "a grid of colorful squares",
]

OCR_LINES = [
    "The quick brown fox jumps over the lazy dog",
    "Pack my box with five dozen liquor jugs",
    "How vexingly quick daft zebras jump",
    "Sphinx of black quartz judge my vow",
    "Jack amazed voters soon resolved to quash",
    "The five boxing wizards jump quickly",
    "Bright vixens jump dozy fowl quack",
    "Jaded zombies acted quaintly but quickly",
    "Waltz bad nymph for quick jigs vex",
    "Glib jocks quiz nymph to vex dwarf",
]
OCR_FOOTER = "nagame evidence sample {i:02d} page from the phase zero corpus"


def clip_image(idx: int) -> Image.Image:
    """Build one deterministic CLIP sample image (512x448-ish, varied aspect)."""
    rng = np.random.default_rng(1000 + idx)
    w, h = [(512, 512), (640, 480), (480, 640), (512, 384)][idx % 4]
    kind = idx % 8
    if kind == 0:  # solid + shape
        img = Image.new("RGB", (w, h), "white")
        d = ImageDraw.Draw(img)
        color = tuple(int(x) for x in rng.integers(0, 256, 3))
        if idx % 2:
            d.ellipse([w * 0.25, h * 0.25, w * 0.75, h * 0.75], fill=color)
        else:
            d.rectangle([w * 0.25, h * 0.25, w * 0.75, h * 0.75], fill=color)
        return img
    if kind == 1:  # stripes
        arr = np.zeros((h, w, 3), dtype=np.uint8)
        band = max(8, h // 16)
        for i in range(0, h, band):
            arr[i : i + band] = rng.integers(0, 256, 3)
        return Image.fromarray(arr)
    if kind == 2:  # gradient
        x = np.linspace(0, 255, w, dtype=np.uint8)
        arr = np.repeat(x[None, :, None], h, axis=0).repeat(3, axis=2)
        arr[:, :, 1] = 255 - arr[:, :, 1]
        return Image.fromarray(arr)
    if kind == 3:  # checkerboard
        cell = max(16, w // 8)
        yy, xx = np.mgrid[0:h, 0:w]
        board = (((xx // cell) + (yy // cell)) % 2 * 255).astype(np.uint8)
        return Image.fromarray(np.repeat(board[:, :, None], 3, axis=2))
    if kind == 4:  # noise
        arr = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
        return Image.fromarray(arr)
    if kind == 5:  # circles / dots
        img = Image.new("RGB", (w, h), tuple(int(x) for x in rng.integers(0, 128, 3)))
        d = ImageDraw.Draw(img)
        for _ in range(24):
            cx, cy = rng.integers(0, w), rng.integers(0, h)
            r = int(rng.integers(6, 60))
            d.ellipse([cx - r, cy - r, cx + r, cy + r],
                      fill=tuple(int(x) for x in rng.integers(128, 256, 3)))
        return img
    if kind == 6:  # split halves
        arr = np.zeros((h, w, 3), dtype=np.uint8)
        arr[:, : w // 2] = rng.integers(0, 256, 3)
        arr[:, w // 2 :] = rng.integers(0, 256, 3)
        return Image.fromarray(arr)
    # grid of blocks
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    cells = 6
    for r in range(cells):
        for c in range(cells):
            d.rectangle(
                [c * w // cells, r * h // cells, (c + 1) * w // cells, (r + 1) * h // cells],
                fill=tuple(int(x) for x in rng.integers(0, 256, 3)),
            )
    return img


def ocr_image(idx: int) -> Image.Image:
    """Build one 1920x1080 OCR sample with several pangram lines."""
    rng = random.Random(2000 + idx)
    img = Image.new("RGB", (1920, 1080), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, 44)
    title_font = ImageFont.truetype(FONT_BOLD, 56)
    d.text((80, 60), f"Evidence Document {idx:02d}", fill="black", font=title_font)
    y = 200
    for line in rng.sample(OCR_LINES, 6):
        d.text((80, y), line, fill="black", font=font)
        y += 90
    d.text((80, 1000), OCR_FOOTER.format(i=idx), fill=(80, 80, 80), font=font)
    return img


def big_jpeg(path: Path) -> None:
    """Write a ~50MP progressive JPEG from a smooth gradient (decode-stress)."""
    w = h = 7071  # 49,999,041 px ~= 50MP
    x = np.linspace(0, 255, w, dtype=np.uint8)
    arr = np.empty((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = x[None, :]
    arr[:, :, 1] = x[:, None]
    arr[:, :, 2] = (((x[None, :] // 17).astype(np.int16)
                     + (x[:, None] // 17).astype(np.int16)) % 256).astype(np.uint8)
    # Seeded per-pixel noise so the file is photo-like (multi-MB), not a
    # trivially compressible gradient, while staying deterministic.
    rng = np.random.default_rng(7)
    noise = rng.integers(-24, 25, (h, w, 1), dtype=np.int16)
    arr = np.clip(arr.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    Image.fromarray(arr).save(path, "JPEG", quality=80, progressive=True)


def huge_pdf(path: Path) -> None:
    """Write a 30-page PDF whose pages are 3000px rasters at 150dpi."""
    page = Image.new("RGB", (3000, 2000), (220, 30, 30))
    page.paste(Image.new("RGB", (750, 500), (30, 30, 220)), (0, 0))
    page.save(path, "PDF", resolution=150.0, save_all=True, append_images=[page] * 29)


def main() -> None:
    """Generate all sample corpora under --out."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--skip-big", action="store_true", help="skip the 50MP JPEG")
    args = ap.parse_args()
    out = Path(args.out)
    (out / "clip").mkdir(parents=True, exist_ok=True)
    (out / "ocr").mkdir(parents=True, exist_ok=True)

    captions = {}
    for idx in range(32):
        name = f"clip{idx:02d}.png"
        clip_image(idx).save(out / "clip" / name)
        captions[name] = CAPTIONS[idx % 8]
    (out / "clip" / "captions.json").write_text(json.dumps(captions, indent=2) + "\n")

    for idx in range(60):
        ocr_image(idx).save(out / "ocr" / f"ocr{idx:02d}.png", optimize=True)

    if not args.skip_big:
        big_jpeg(out / "big50mp.jpg")
    huge_pdf(out / "huge.pdf")
    # Corrupt: valid SOI + truncated entropy garbage.
    (out / "corrupt.jpg").write_bytes(b"\xff\xd8\xff\xe0" + bytes(range(256)) * 8 + b"\xff\xd9")
    print(f"samples written to {out}")
    for p in sorted(out.rglob("*")):
        if p.is_file():
            print(f"  {p.relative_to(out)}  {p.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
