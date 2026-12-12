"""Preview generation child: runs inside the capped subprocess.

Reads one Item dir, writes code-defined derivatives next to the
original (tmp+rename per file, so a killed child never leaves a torn
derivative masquerading as present), and prints one JSON result line
on stdout: {derivatives, thumbhash, palette, phash, width, height,
duration_ms, warnings}. Heavy imports (Pillow, pillow-heif) live here
so the parent/worker process stays light.
"""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from nagame.preview import (
    PALETTE_MAX_COLORS,
    POSTER_LONG_EDGE,
    PREVIEW_LONG_EDGE,
    SPRITE_CELL,
    SPRITE_COLS,
    SPRITE_FRAMES,
    THUMB_TIERS,
    VIDEO_EXTS,
    compute_phash,
    sanitize_svg,
    svg_dimensions,
    thumbhash_rgba,
)

WEBP_QUALITY = 82


class ChildError(RuntimeError):
    """Generation failed for this Item (parent maps it to preview failed)."""


def _atomic_save_webp(image: Any, path: Path) -> None:
    """Save a WebP via tmp+rename inside the Item dir."""
    tmp = path.parent / f".{path.name}.tmp-{os.getpid()}"
    try:
        image.save(tmp, "WEBP", quality=WEBP_QUALITY, method=4)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _register_heif() -> None:
    """Register HEIC/AVIF openers when pillow-heif is importable."""
    try:
        import pillow_heif
    except ImportError:
        return
    with contextlib.suppress(Exception):  # Pillow still handles common formats
        pillow_heif.register_heif_opener()


def _ftyp_brand(path: Path) -> bytes:
    """ISO-BMFF major brand (first 12 bytes), for mis-sniffed HEIC/JXL."""
    try:
        with path.open("rb") as fh:
            header = fh.read(12)
    except OSError:
        return b""
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return header[8:12]
    return b""


def _flatten(image: Any) -> Any:
    """Composite alpha/CMYK/palette images onto white, returning RGB."""
    from PIL import ImageOps

    image = ImageOps.exif_transpose(image)
    if image.format == "GIF" or getattr(image, "n_frames", 1) > 1:
        image.seek(0)
        image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        from PIL import Image

        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[3])
        return canvas
    if image.mode == "P":
        return image.convert("RGB")
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _resized(image: Any, long_edge: int) -> Any:
    """Copy resized to fit `long_edge` (never upscales)."""
    from PIL import Image

    if max(image.size) <= long_edge:
        return image.copy()
    out = image.copy()
    out.thumbnail((long_edge, long_edge), Image.Resampling.LANCZOS)
    return out


def _palette(image: Any) -> list[str]:
    """Up to PALETTE_MAX_COLORS dominant colors as #rrggbb, by population."""
    from PIL import Image

    small = _resized(image, 128)
    quantized = small.quantize(colors=PALETTE_MAX_COLORS, method=Image.Quantize.MEDIANCUT)
    palette_rgb = quantized.getpalette() or []
    colors = []
    for count, index in sorted(quantized.getcolors() or [], reverse=True):
        if count <= 0 or index * 3 + 2 >= len(palette_rgb):
            continue
        r, g, b = palette_rgb[index * 3 : index * 3 + 3]
        colors.append(f"#{r:02x}{g:02x}{b:02x}")
    return colors[:PALETTE_MAX_COLORS]


def _thumbhash_b64(image: Any) -> str | None:
    """ThumbHash (base64) encoded from a <=100px thumbnail only."""
    import base64

    from PIL import Image

    small = image.convert("RGBA")
    small.thumbnail((100, 100), Image.Resampling.LANCZOS)
    raw = thumbhash_rgba(small.size[0], small.size[1], small.tobytes())
    return base64.b64encode(raw).decode("ascii")


def _raster_derivatives(
    image: Any,
    item_dir: Path,
    *,
    display_name: str,
    display_edge: int,
) -> dict[str, Any]:
    """Write preview/poster + thumb tiers; return thumbhash/palette/phash."""
    working = _resized(
        image, (PREVIEW_LONG_EDGE if display_name == "preview.webp" else display_edge)
    )
    derivatives: list[str] = []
    _atomic_save_webp(working, item_dir / display_name)
    derivatives.append(display_name)
    for tier in THUMB_TIERS:
        name = f"thumb{tier}.webp"
        _atomic_save_webp(_resized(working, tier), item_dir / name)
        derivatives.append(name)
    return {
        "derivatives": derivatives,
        "width": image.size[0],
        "height": image.size[1],
        "thumbhash": _thumbhash_b64(working),
        "palette": _palette(working),
        "phash": compute_phash(working),
    }


def _open_image(path: Path) -> Any:
    """Open + flatten a still/animated-first-frame image via Pillow."""
    from PIL import Image

    _register_heif()
    with Image.open(path) as opened:
        image = _flatten(opened)
        image.load()
        return image.copy()


def _ffmpeg_still(source: Path, dest: Path, at_seconds: float) -> bool:
    """Extract one frame as PNG; True on success (ffmpeg must exist)."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return False
    completed = subprocess.run(  # noqa: S603 - argv built from Item paths
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-ss",
            f"{at_seconds:.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            str(dest),
        ],
        capture_output=True,
        text=True,
        timeout=55,
    )
    return completed.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def _probe_duration_ms(source: Path) -> int | None:
    """Container duration via ffprobe, or None when unavailable."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    try:
        completed = subprocess.run(  # noqa: S603 - argv built from Item paths
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(source),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        data = json.loads(completed.stdout or "{}")
        seconds = float(data["format"]["duration"])
        return int(round(seconds * 1000))
    except (KeyError, TypeError, ValueError, subprocess.SubprocessError, OSError):
        return None


def _video_derivatives(source: Path, item_dir: Path, tmp_dir: Path) -> dict[str, Any]:
    """Poster @10% + thumbs + scrub sprite; original is never transcoded."""
    duration_ms = _probe_duration_ms(source)
    poster_at = (duration_ms / 1000 * 0.10) if duration_ms else 0.0
    frame = tmp_dir / "poster.png"
    if not _ffmpeg_still(source, frame, poster_at) and not _ffmpeg_still(source, frame, 0.0):
        raise ChildError("ffmpeg could not extract a poster frame")
    image = _open_image(frame)
    result = _raster_derivatives(
        image, item_dir, display_name="poster.webp", display_edge=POSTER_LONG_EDGE
    )
    result["duration_ms"] = duration_ms
    warnings: list[str] = []
    sprite = _make_sprite(source, item_dir, tmp_dir, duration_ms, warnings)
    if sprite is not None:
        result["derivatives"].append(sprite)
    result["warnings"] = warnings
    return result


def _make_sprite(
    source: Path,
    item_dir: Path,
    tmp_dir: Path,
    duration_ms: int | None,
    warnings: list[str],
) -> str | None:
    """10-frame scrub sheet (5x2 cells); best-effort, None when all fail."""
    from PIL import Image

    duration_s = (duration_ms / 1000) if duration_ms else float(SPRITE_FRAMES)
    cells = []
    for index in range(SPRITE_FRAMES):
        at = duration_s * (0.05 + 0.90 * index / max(SPRITE_FRAMES - 1, 1))
        frame_path = tmp_dir / f"sprite-{index}.png"
        cell = Image.new("RGB", SPRITE_CELL, (0, 0, 0))
        if _ffmpeg_still(source, frame_path, at):
            try:
                frame_img = _open_image(frame_path)
                frame_img.thumbnail(SPRITE_CELL, Image.Resampling.LANCZOS)
                cell.paste(
                    frame_img,
                    (
                        (SPRITE_CELL[0] - frame_img.size[0]) // 2,
                        (SPRITE_CELL[1] - frame_img.size[1]) // 2,
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - sprite is best-effort
                warnings.append(f"sprite frame {index} skipped: {exc}")
        else:
            warnings.append(f"sprite frame {index} skipped: ffmpeg failed")
        cells.append(cell)
    if not any(cell.getbbox() for cell in cells):
        return None
    rows = (SPRITE_FRAMES + SPRITE_COLS - 1) // SPRITE_COLS
    sheet = Image.new(
        "RGB",
        (SPRITE_COLS * SPRITE_CELL[0], rows * SPRITE_CELL[1]),
        (0, 0, 0),
    )
    for index, cell in enumerate(cells):
        sheet.paste(
            cell, ((index % SPRITE_COLS) * SPRITE_CELL[0], (index // SPRITE_COLS) * SPRITE_CELL[1])
        )
    _atomic_save_webp(sheet, item_dir / "sprite.webp")
    return "sprite.webp"


def _pdf_derivatives(source: Path, item_dir: Path, tmp_dir: Path) -> dict[str, Any]:
    """Page-1 raster via pdftoppm drives the image derivative set."""
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        raise ChildError("pdftoppm not available in this environment")
    prefix = tmp_dir / "page"
    completed = subprocess.run(  # noqa: S603 - argv built from Item paths
        [
            pdftoppm,
            "-png",
            "-r",
            "150",
            "-f",
            "1",
            "-l",
            "1",
            "-singlefile",
            str(source),
            str(prefix),
        ],
        capture_output=True,
        text=True,
        timeout=55,
    )
    raster = Path(f"{prefix}.png")
    if completed.returncode != 0 or not raster.is_file():
        detail = (completed.stderr or "pdftoppm failed").strip().splitlines()
        raise ChildError(detail[-1][:200] if detail else "pdftoppm failed")
    image = _open_image(raster)
    return _raster_derivatives(
        image, item_dir, display_name="preview.webp", display_edge=PREVIEW_LONG_EDGE
    )


def _svg_derivatives(source: Path, item_dir: Path) -> dict[str, Any]:
    """Sanitize the SVG; the derivative (not the original) is served."""
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ChildError(f"unreadable SVG: {exc}") from exc
    sanitized = sanitize_svg(text)  # ValueError propagates as failure detail
    width, height = svg_dimensions(sanitized)
    dest = item_dir / "sanitized.svg"
    tmp = item_dir / f".sanitized.svg.tmp-{os.getpid()}"
    tmp.write_text(sanitized, encoding="utf-8")
    tmp.replace(dest)
    return {
        "derivatives": ["sanitized.svg"],
        "width": width,
        "height": height,
        "thumbhash": None,
        "palette": [],
        "phash": None,
        "duration_ms": None,
    }


def generate(item_dir: Path, ext: str, kind: str) -> dict[str, Any]:
    """Generate all derivatives for one Item; return the result summary."""
    originals = sorted(item_dir.glob("original.*"))
    if not originals:
        raise ChildError("no original file in item directory")
    source = originals[0]
    ext = ext.lower().lstrip(".")
    brand = _ftyp_brand(source)
    tmp_dir = Path(tempfile.mkdtemp(dir=item_dir, prefix=".preview-tmp-"))
    try:
        if ext == "svg" or kind == "svg":
            return _svg_derivatives(source, item_dir)
        if ext == "pdf":
            return _pdf_derivatives(source, item_dir, tmp_dir)
        is_image_brand = brand in {
            b"heic",
            b"heix",
            b"mif1",
            b"msf1",
            b"avif",
            b"avis",
            b"jxl ",
            b"jxlc",
        }
        if ext in VIDEO_EXTS and not is_image_brand:
            return _video_derivatives(source, item_dir, tmp_dir)
        try:
            image = _open_image(source)
        except Exception as first_exc:  # noqa: BLE001 - ffmpeg still fallback
            frame = tmp_dir / "still.png"
            if not _ffmpeg_still(source, frame, 0.0):
                raise ChildError(f"cannot decode image: {first_exc}") from first_exc
            image = _open_image(frame)
        return _raster_derivatives(
            image, item_dir, display_name="preview.webp", display_edge=PREVIEW_LONG_EDGE
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint: print one JSON result line; nonzero exit on failure."""
    parser = argparse.ArgumentParser(description="nagame preview generation child")
    parser.add_argument("--item-dir", required=True)
    parser.add_argument("--ext", required=True)
    parser.add_argument("--kind", default="")
    args = parser.parse_args(argv)
    try:
        result = generate(Path(args.item_dir), args.ext, args.kind)
    except Exception as exc:  # noqa: BLE001 - exit code + stderr are the contract
        print(f"preview_child: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    result.setdefault("warnings", [])
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
