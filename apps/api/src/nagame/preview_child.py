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


# OKLab histogram (P10, ADR 0003): sparse bins over a 24-bin-per-axis grid
# (L in [0,1], a/b in [-0.4, 0.4]); each bin keeps its mean Lab + weight.

HISTOGRAM_BINS_PER_AXIS = 24
HISTOGRAM_MAX_BINS = 512
PDF_TEXT_MAX_CHARS = 1_000_000


def _srgb_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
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


def _oklab_to_srgb_hex(lab: tuple[float, float, float]) -> str:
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


def _color_histogram(image: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Sparse OKLab histogram + palette-8 derived from its top bins (P10).

    Samples a <=128px thumbnail; bins are 24^3-grid cells keeping mean
    Lab and pixel weight, capped to the HISTOGRAM_MAX_BINS heaviest.
    """
    small = _resized(image, 128).convert("RGB")
    pixels = list(small.getdata())
    total = max(1, len(pixels))
    bins: dict[tuple[int, int, int], list[float]] = {}
    for r, g, b in pixels:
        lab = _srgb_to_oklab(int(r), int(g), int(b))
        key = (
            min(23, max(0, int(lab[0] * HISTOGRAM_BINS_PER_AXIS))),
            min(23, max(0, int((lab[1] + 0.4) / 0.8 * HISTOGRAM_BINS_PER_AXIS))),
            min(23, max(0, int((lab[2] + 0.4) / 0.8 * HISTOGRAM_BINS_PER_AXIS))),
        )
        acc = bins.setdefault(key, [0.0, 0.0, 0.0, 0.0])
        acc[0] += lab[0]
        acc[1] += lab[1]
        acc[2] += lab[2]
        acc[3] += 1
    sparse: list[dict[str, Any]] = []
    for sum_l, sum_a, sum_b, count in bins.values():
        sparse.append(
            {
                "l": round(sum_l / count, 4),
                "a": round(sum_a / count, 4),
                "b": round(sum_b / count, 4),
                "w": round(count / total, 6),
            }
        )
    sparse.sort(key=lambda bin_: bin_["w"], reverse=True)
    sparse = sparse[:HISTOGRAM_MAX_BINS]
    palette: list[str] = []
    for bin_ in sparse:
        hex_color = _oklab_to_srgb_hex((bin_["l"], bin_["a"], bin_["b"]))
        if hex_color not in palette:
            palette.append(hex_color)
        if len(palette) >= PALETTE_MAX_COLORS:
            break
    return sparse, palette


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
    histogram, palette = _color_histogram(working)
    return {
        "derivatives": derivatives,
        "width": image.size[0],
        "height": image.size[1],
        "thumbhash": _thumbhash_b64(working),
        "palette": palette,
        "color_histogram": histogram,
        "phash": compute_phash(working),
    }


def _exif_value(value: Any) -> Any:
    """Normalize one EXIF value: rationals -> float, bytes/str cleaned."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore").strip() or None
    if isinstance(value, str):
        return value.strip() or None
    try:
        return float(value)  # IFDRational and friends
    except (TypeError, ValueError):
        return value


def _extract_exif(source: Path) -> dict[str, Any]:
    """EXIF basics for still images (P3): make/model/datetime/orientation/ISO/focal/exposure.

    Orientation is already applied to derivatives by `_flatten`
    (exif_transpose); the raw value is recorded for facets only.
    `taken_at` derives from DateTimeOriginal, falling back to DateTime.
    """
    from PIL import Image

    _register_heif()
    try:
        with Image.open(source) as image:
            exif = image.getexif()
            if not exif:
                return {}
            merged: dict[int, Any] = dict(exif)
            with contextlib.suppress(KeyError, IndexError, TypeError, ValueError):
                merged.update(image.getexif().get_ifd(0x8769))  # Exif IFD
    except Exception:  # noqa: BLE001 - EXIF is best-effort enrichment
        return {}
    named = {
        "make": merged.get(271),
        "model": merged.get(272),
        "orientation": merged.get(274),
        "datetime": merged.get(306),
        "exposure_time": merged.get(33434),
        "f_number": merged.get(33437),
        "iso": merged.get(34855),
        "datetime_original": merged.get(36867),
        "focal_length": merged.get(37386),
    }
    result: dict[str, Any] = {}
    for key, value in named.items():
        if value is None:
            continue
        normalized = _exif_value(value)
        if normalized is not None:
            result[key] = normalized
    taken_raw = result.get("datetime_original") or result.get("datetime")
    if isinstance(taken_raw, str):
        from datetime import UTC, datetime

        try:
            parsed = datetime.strptime(taken_raw, "%Y:%m:%d %H:%M:%S").replace(tzinfo=UTC)
            result["taken_at"] = parsed.isoformat()
        except ValueError:
            pass
    return result


def _probe_format_tags(source: Path) -> dict[str, Any]:
    """ffprobe format tags (video EXIF basics, P3); {} when unavailable."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return {}
    try:
        completed = subprocess.run(  # noqa: S603 - argv built from Item paths
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format_tags=creation_time,make,model,com.apple.quicktime.make,com.apple.quicktime.model",
                "-of",
                "json",
                str(source),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        data = json.loads(completed.stdout or "{}")
        tags = {str(k).lower(): v for k, v in (data.get("format", {}).get("tags") or {}).items()}
    except (ValueError, subprocess.SubprocessError, OSError):
        return {}
    result: dict[str, Any] = {}
    make = tags.get("make") or tags.get("com.apple.quicktime.make")
    model = tags.get("model") or tags.get("com.apple.quicktime.model")
    if make:
        result["make"] = make
    if model:
        result["model"] = model
    created = tags.get("creation_time")
    if created:
        result["datetime_original"] = created
        result["taken_at"] = str(created).replace("Z", "+00:00")
    return result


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
    video_exif = _probe_format_tags(source)
    if video_exif:
        result["exif"] = video_exif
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


def _extract_pdf_text(source: Path) -> str:
    """Text layer via pdftotext (P2); "" when unavailable or scanned (silent)."""
    pdftotext = shutil.which("pdftotext")
    if pdftotext is None:
        return ""
    try:
        completed = subprocess.run(  # noqa: S603 - argv built from Item paths
            [pdftotext, "-layout", str(source), "-"],
            capture_output=True,
            text=True,
            timeout=55,
        )
    except (subprocess.SubprocessError, OSError):
        return ""
    if completed.returncode != 0:
        return ""
    # pdftotext emits a form feed per page; scanned PDFs yield only that.
    return (completed.stdout or "").replace("\f", "\n").strip()[:PDF_TEXT_MAX_CHARS]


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
    result = _raster_derivatives(
        image, item_dir, display_name="preview.webp", display_edge=PREVIEW_LONG_EDGE
    )
    result["pdf_text"] = _extract_pdf_text(source)
    return result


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
        result = _raster_derivatives(
            image, item_dir, display_name="preview.webp", display_edge=PREVIEW_LONG_EDGE
        )
        exif = _extract_exif(source)
        if exif:
            result["exif"] = exif
        return result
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
