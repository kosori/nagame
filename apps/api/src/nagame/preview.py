"""Preview pipeline: capped-child derivatives + SVG sanitation.

Derivatives are code-defined files inside the per-Item dir (presence =
file exists; there is no derivatives table):

  images/pdf  thumb128.webp thumb256.webp thumb512.webp thumb1024.webp preview.webp
  video       thumb128.webp thumb256.webp thumb512.webp thumb1024.webp poster.webp sprite.webp
  svg         sanitized.svg
  all raster  preview.json sidecar (thumbhash, palette-8, phash, names)

Generation always runs in a capped child process (wall timeout +
RLIMIT_AS/CPU via an exec bootstrap, process-group kill on timeout), so
a 50MP/progressive/corrupt payload can only kill its own child. The
light worker runs one job at a time (jobs.run_loop is sequential), hence
preview concurrency is 1. Failures set retryable `preview_status`
(meta.json first, then the DB projection) and re-raise so the jobs
service records attempts/backoff/`last_error`.
"""

import contextlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from nagame.color import filter_histogram_bins, kmeans_palette
from nagame.jobs import JobRecord, enqueue_job, register_handler
from nagame.store import (
    atomic_write_json,
    item_dir_for,
    item_lock,
    mutate_item_meta_first,
    new_ulid,
)
from nagame.tables import item_color_histograms, item_text, items

if TYPE_CHECKING:
    from PIL.Image import Image as PILImage

PREVIEW_TIMEOUT_SECONDS = 60.0
PREVIEW_MEMORY_BYTES = 1024 * 1024 * 1024  # 1 GiB RLIMIT_AS for the child
THUMB_TIERS = (128, 256, 512, 1024)  # long-edge WebP tiers, never upscaled
WEBP_QUALITY = 82  # shared by the generation child and the thumb backfill
PREVIEW_LONG_EDGE = 2048  # display derivative long-edge cap
POSTER_LONG_EDGE = 1024
THUMBHASH_MAX_EDGE = 100  # ThumbHash inputs must fit 100x100
PALETTE_MAX_COLORS = 8
SPRITE_FRAMES = 10
SPRITE_COLS = 5
SPRITE_CELL = (320, 180)

SVG_CONTENT_SECURITY_POLICY = "default-src 'none'; sandbox"
SVG_SERVE_HEADERS: dict[str, str] = {
    "Content-Security-Policy": SVG_CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
}

VIDEO_EXTS = frozenset({"mp4", "mov", "webm", "mkv", "avi", "m4v"})


class PreviewError(RuntimeError):
    """Preview generation failed; the Item stays retryable."""


class PreviewNotFoundError(PreviewError):
    """No Item exists for the given id (HTTP 404 at the adapter)."""


class PreviewNotRetryableError(PreviewError):
    """The Item exists but its preview cannot be retried now (HTTP 409).

    Covers every non-failed `preview_status` (pending incl. an already
    running/queued preview, done, skipped) and trashed Items.
    """


@dataclass(frozen=True)
class PreviewCaps:
    """Resource caps applied to every preview child process."""

    timeout_seconds: float = PREVIEW_TIMEOUT_SECONDS
    memory_bytes: int = PREVIEW_MEMORY_BYTES
    cpu_seconds: int | None = None  # defaults to ceil(timeout)

    def effective_cpu_seconds(self) -> int:
        """CPU limit in seconds (defaults to the wall timeout)."""
        if self.cpu_seconds is not None:
            return self.cpu_seconds
        return max(1, math.ceil(self.timeout_seconds))


@dataclass(frozen=True)
class CappedResult:
    """Outcome of one capped child run."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


def svg_serve_headers() -> dict[str, str]:
    """Response headers #12 must send when serving sanitized SVG."""
    return dict(SVG_SERVE_HEADERS)


_RLIMIT_BOOTSTRAP = (
    "import os,resource,sys\n"
    "mem=int(os.environ.get('NAGAME_CAP_MEM_BYTES','0'))\n"
    "cpu=int(os.environ.get('NAGAME_CAP_CPU_SECONDS','0'))\n"
    "fsize=int(os.environ.get('NAGAME_CAP_FSIZE_BYTES','0'))\n"
    "if mem: resource.setrlimit(resource.RLIMIT_AS,(mem,mem))\n"
    "if cpu: resource.setrlimit(resource.RLIMIT_CPU,(cpu,cpu))\n"
    "if fsize: resource.setrlimit(resource.RLIMIT_FSIZE,(fsize,fsize))\n"
    "os.execvp(sys.argv[1],sys.argv[1:])\n"
)


def run_capped(argv: list[str], caps: PreviewCaps | None = None) -> CappedResult:
    """Run `argv` in its own process group under timeout + rlimits.

    Limits are applied by a tiny bootstrap that execs the real command
    (no `preexec_fn`, which is unsafe beside the worker heartbeat
    thread). On wall timeout the whole process group gets SIGKILL, so
    grandchildren (ffmpeg/pdftoppm) die with the child.
    """
    caps = caps if caps is not None else PreviewCaps()
    env = {
        **os.environ,
        "NAGAME_CAP_MEM_BYTES": str(caps.memory_bytes),
        "NAGAME_CAP_CPU_SECONDS": str(caps.effective_cpu_seconds()),
        "NAGAME_CAP_FSIZE_BYTES": str(2 * 1024 * 1024 * 1024),
    }
    proc = subprocess.Popen(  # noqa: S603 - argv is built by nagame itself
        [sys.executable, "-c", _RLIMIT_BOOTSTRAP, *argv],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env=env,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=caps.timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        stdout, stderr = proc.communicate(timeout=10)
    return CappedResult(
        returncode=proc.returncode if proc.returncode is not None else -1,
        stdout=stdout or "",
        stderr=(stderr or "")[-4000:],
        timed_out=timed_out,
    )


# --- ThumbHash encoder -----------------------------------------------------
# Faithful port of Evan Wallace's reference encoder (evanw/thumbhash, MIT);
# `round` is JS Math.round (half toward +infinity), not Python banker's.


def _js_round(value: float) -> int:
    """JS Math.round: floor(value + 0.5)."""
    return math.floor(value + 0.5)


def thumbhash_rgba(width: int, height: int, rgba: bytes) -> bytes:
    """Encode row-major RGBA bytes (each dim <=100) to ThumbHash bytes."""
    if width > THUMBHASH_MAX_EDGE or height > THUMBHASH_MAX_EDGE:
        raise ValueError(f"{width}x{height} doesn't fit in 100x100")
    if len(rgba) < width * height * 4:
        raise ValueError("rgba buffer smaller than width*height*4")

    avg_r = avg_g = avg_b = avg_a = 0.0
    for i in range(width * height):
        j = i * 4
        alpha = rgba[j + 3] / 255
        avg_r += alpha / 255 * rgba[j]
        avg_g += alpha / 255 * rgba[j + 1]
        avg_b += alpha / 255 * rgba[j + 2]
        avg_a += alpha
    if avg_a:
        avg_r /= avg_a
        avg_g /= avg_a
        avg_b /= avg_a

    has_alpha = avg_a < width * height
    l_limit = 5 if has_alpha else 7
    lx = max(1, _js_round(l_limit * width / max(width, height)))
    ly = max(1, _js_round(l_limit * height / max(width, height)))
    luma: list[float] = []
    pchan: list[float] = []
    qchan: list[float] = []
    achan: list[float] = []
    for i in range(width * height):
        j = i * 4
        alpha = rgba[j + 3] / 255
        r = avg_r * (1 - alpha) + alpha / 255 * rgba[j]
        g = avg_g * (1 - alpha) + alpha / 255 * rgba[j + 1]
        b = avg_b * (1 - alpha) + alpha / 255 * rgba[j + 2]
        luma.append((r + g + b) / 3)
        pchan.append((r + g) / 2 - b)
        qchan.append(r - g)
        achan.append(alpha)

    def encode_channel(channel: list[float], nx: int, ny: int) -> tuple[float, list[float], float]:
        """DCT one channel into (dc, ac terms, scale), per the reference."""
        dc = 0.0
        ac: list[float] = []
        scale = 0.0
        fx = [0.0] * width
        for cy in range(ny):
            cx = 0
            while cx * ny < nx * (ny - cy):
                f = 0.0
                for x in range(width):
                    fx[x] = math.cos(math.pi / width * cx * (x + 0.5))
                for y in range(height):
                    fy = math.cos(math.pi / height * cy * (y + 0.5))
                    base = y * width
                    for x in range(width):
                        f += channel[base + x] * fx[x] * fy
                f /= width * height
                if cx > 0 or cy > 0:
                    ac.append(f)
                    scale = max(scale, abs(f))
                else:
                    dc = f
                cx += 1
        if scale:
            ac = [0.5 + 0.5 / scale * f for f in ac]
        return dc, ac, scale

    l_dc, l_ac, l_scale = encode_channel(luma, max(3, lx), max(3, ly))
    p_dc, p_ac, p_scale = encode_channel(pchan, 3, 3)
    q_dc, q_ac, q_scale = encode_channel(qchan, 3, 3)
    if has_alpha:
        a_dc, a_ac, a_scale = encode_channel(achan, 5, 5)
    else:
        a_dc, a_ac, a_scale = 0.0, [], 0.0

    is_landscape = width > height
    header24 = (
        _js_round(63 * l_dc)
        | (_js_round(31.5 + 31.5 * p_dc) << 6)
        | (_js_round(31.5 + 31.5 * q_dc) << 12)
        | (_js_round(31 * l_scale) << 18)
        | (int(has_alpha) << 23)
    )
    header16 = (
        (ly if is_landscape else lx)
        | (_js_round(63 * p_scale) << 3)
        | (_js_round(63 * q_scale) << 9)
        | (int(is_landscape) << 15)
    )
    thumb_hash = [
        header24 & 255,
        (header24 >> 8) & 255,
        (header24 >> 16) & 255,
        header16 & 255,
        (header16 >> 8) & 255,
    ]
    ac_start = 6 if has_alpha else 5
    if has_alpha:
        thumb_hash.append(_js_round(15 * a_dc) | (_js_round(15 * a_scale) << 4))
    channels = [l_ac, p_ac, q_ac, a_ac] if has_alpha else [l_ac, p_ac, q_ac]
    ac_index = 0
    for ac in channels:
        for f in ac:
            idx = ac_start + (ac_index >> 1)
            while len(thumb_hash) <= idx:
                thumb_hash.append(0)
            thumb_hash[idx] |= _js_round(15 * f) << ((ac_index & 1) << 2)
            ac_index += 1
    return bytes(thumb_hash)


def compute_phash(image: "PILImage") -> str:
    """64-bit DCT perceptual hash (16 hex) of an RGB PIL image."""
    from PIL import Image

    gray = image.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
    pixels = [float(v) for v in gray.tobytes()]
    coeffs: list[float] = []
    for v in range(8):
        for u in range(8):
            total = 0.0
            for y in range(32):
                fy = math.cos(math.pi / 32 * v * (y + 0.5))
                base = y * 32
                row = 0.0
                for x in range(32):
                    row += pixels[base + x] * math.cos(math.pi / 32 * u * (x + 0.5))
                total += row * fy
            coeffs.append(total)
    rest = sorted(coeffs[1:])
    median = (rest[31] + rest[32]) / 2 if len(rest) == 63 else rest[len(rest) // 2]
    bits = 0
    for i, coeff in enumerate(coeffs):
        if i == 0:
            continue
        if coeff > median:
            bits |= 1 << (63 - i)
    return f"{bits:016x}"


# --- SVG sanitation ---------------------------------------------------------

_BLOCKED_ELEMENTS = frozenset(
    {"script", "foreignobject", "iframe", "embed", "object", "handler", "listener"}
)
_DOCTYPE_ENTITY_RE = re.compile(r"<!ENTITY", re.IGNORECASE)
_DOCTYPE_RE = re.compile(r"<!DOCTYPE(?:[^>\[\]]|\[[^\]]*\])*>", re.DOTALL)
_URL_RE = re.compile(r"url\(\s*([^)]*)\)", re.IGNORECASE)


def _localname(tag: str) -> str:
    """Strip an XML namespace from an ElementTree tag/attribute name."""
    return tag.rsplit("}", 1)[-1]


def _is_safe_link(value: str) -> bool:
    """True for fragment-only refs and inline data:image refs."""
    compact = re.sub(r"[\x00-\x20]+", "", value)
    lowered = compact.lower()
    return lowered.startswith("#") or lowered.startswith("data:image/")


def _clean_style(value: str) -> str | None:
    """Drop a style attribute if it reaches outside the document."""
    lowered = value.lower()
    if "javascript:" in lowered or "expression(" in lowered or "@import" in lowered:
        return None
    for target in _URL_RE.findall(value):
        target = target.strip().strip("'\"")
        if target and not _is_safe_link(target):
            return None
    return value


def _clean_element(elem: ET.Element) -> None:
    """Recursively drop blocked elements and unsafe attributes, in place."""
    for child in list(elem):
        if _localname(child.tag).lower() in _BLOCKED_ELEMENTS:
            elem.remove(child)
            continue
        _clean_element(child)
    if _localname(elem.tag).lower() == "style":
        text = elem.text or ""
        text = re.sub(r"@import[^;]+;", "", text, flags=re.IGNORECASE)
        text = _URL_RE.sub(
            lambda m: (
                m.group(0) if _is_safe_link(m.group(1).strip().strip("'\"")) else "url(#blocked)"
            ),
            text,
        )
        text = re.sub(r"javascript:[^\s;\"']*", "", text, flags=re.IGNORECASE)
        elem.text = text
    for attr in list(elem.attrib):
        name = _localname(attr).lower()
        value = elem.attrib[attr]
        compact = re.sub(r"[\x00-\x20]+", "", value).lower()
        if name.startswith("on"):
            del elem.attrib[attr]
        elif name in {"href", "src"}:
            if not _is_safe_link(value):
                del elem.attrib[attr]
        elif name == "style":
            cleaned = _clean_style(value)
            if cleaned is None:
                del elem.attrib[attr]
            else:
                elem.attrib[attr] = cleaned
        elif "javascript:" in compact or "data:text/html" in compact:
            del elem.attrib[attr]


def sanitize_svg(text: str) -> str:
    """Strip script/handlers/javascript:/external refs from an SVG string.

    The result is served only as an image resource (never inlined) with
    `svg_serve_headers()`. Raises ValueError on ENTITY declarations
    (XXE/billion-laughs surface), non-SVG roots, and malformed XML.
    """
    if _DOCTYPE_ENTITY_RE.search(text):
        raise ValueError("SVG with ENTITY declarations is rejected")
    cleaned = _DOCTYPE_RE.sub("", text, count=1)
    # Register source prefixes so serialization keeps readable names.
    with contextlib.suppress(ET.ParseError):  # strict parse below reports malformed input
        for _event, (prefix, uri) in ET.iterparse(StringIO(cleaned), events=("start-ns",)):
            with contextlib.suppress(ValueError):
                ET.register_namespace(prefix or "", uri)
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise ValueError(f"malformed SVG: {exc}") from exc
    if _localname(root.tag).lower() != "svg":
        raise ValueError("document root is not <svg>")
    _clean_element(root)
    body = ET.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}'


def svg_dimensions(text: str) -> tuple[int | None, int | None]:
    """(width, height) from root attrs or viewBox of a (sanitized) SVG."""
    try:
        root = ET.fromstring(_DOCTYPE_RE.sub("", text, count=1))
    except ET.ParseError:
        return None, None

    def _int(value: str | None) -> int | None:
        """Leading integer of a length like `100` or `100px`, else None."""
        if value is None:
            return None
        match = re.match(r"\s*(\d+)", value)
        return int(match.group(1)) if match else None

    width = _int(root.get("width"))
    height = _int(root.get("height"))
    if (width is None or height is None) and root.get("viewBox"):
        parts = root.get("viewBox", "").replace(",", " ").split()
        if len(parts) == 4:
            try:
                if width is None:
                    width = int(float(parts[2]))
                if height is None:
                    height = int(float(parts[3]))
            except ValueError:
                pass
    return width, height


# --- Item status bookkeeping (meta.json first, then DB) --------------------


def _item_db_seq(engine: Engine, item_id: str) -> int:
    """Current projection meta_seq for an Item (read inside the item lock)."""
    with engine.connect() as conn:
        seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar()
    return int(seq or 0)


def _parse_iso_datetime(value: str) -> datetime | None:
    """Parse an ISO-8601 taken_at (EXIF backfill) or None."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _apply_preview_result(
    engine: Engine,
    library_path: Path,
    item_id: str,
    result: dict[str, Any],
) -> None:
    """Persist a successful child result: meta.json, preview.json, DB.

    The child already ran (no lock is held during its execution); the
    meta re-read, merge, seq bump, meta write and projection all happen
    inside the item lock via `mutate_item_meta_first`.
    """
    with engine.connect() as conn:
        row = conn.execute(select(items).where(items.c.id == item_id)).mappings().first()
    if row is None:
        raise PreviewError(f"item {item_id} not found")
    preview_info: dict[str, Any] = {
        "derivatives": list(result.get("derivatives", [])),
        "palette": list(result.get("palette", [])),
        "phash": result.get("phash"),
    }
    item_dir = item_dir_for(library_path, str(row["sha256"]), item_id)
    exif: dict[str, Any] = dict(result.get("exif") or {})

    # OKLab histogram (P10): sidecar truth + DB row; palette derived above.
    histogram: list[dict[str, Any]] = list(result.get("color_histogram") or [])
    sidecar = {
        "thumbhash": result.get("thumbhash"),
        "palette": preview_info["palette"],
        "phash": preview_info["phash"],
        "derivatives": [*preview_info["derivatives"], "preview.json"],
    }
    if histogram:
        sidecar["color_histogram"] = histogram
    pdf_text: str | None = result.get("pdf_text") if "pdf_text" in result else None

    def _mutate(meta: dict) -> None:
        """Merge the child result into the fresh (in-lock) meta."""
        if "id" not in meta:
            raise PreviewError(f"meta.json missing for item {item_id}")
        meta["preview_status"] = "done"
        meta["thumbhash"] = result.get("thumbhash")
        meta_media = dict(meta.get("media") or {})
        meta_media["preview"] = preview_info
        # EXIF basics (P3): recorded under media.exif; taken_at backfills
        # meta + projection consistently when ingest left it empty.
        if exif:
            meta_media["exif"] = exif
        meta["media"] = meta_media
        for field in ("width", "height", "duration_ms"):
            if result.get(field) is not None:
                meta[field] = result[field]
        if exif.get("taken_at") and not meta.get("taken_at"):
            meta["taken_at"] = exif["taken_at"]

    def _project(meta: dict) -> None:
        """Sidecars + DB projection, after meta.json lands (S5).

        Writes preview.json, the ai/ histogram + PDF-text sidecars (truth
        split), then one DB transaction: item update (with meta_seq),
        histogram upsert, PDF `item_text` upsert (P2/P3/P10).
        """
        values: dict[str, Any] = {
            "preview_status": "done",
            "thumbhash": meta.get("thumbhash"),
            "media": meta.get("media") or {},
            "meta_seq": int(meta["meta_seq"]),
        }
        for field in ("width", "height", "duration_ms"):
            if result.get(field) is not None:
                values[field] = result[field]
        taken_at = _parse_iso_datetime(str(meta["taken_at"])) if meta.get("taken_at") else None
        if taken_at is not None:
            values["taken_at"] = taken_at
        atomic_write_json(item_dir / "preview.json", sidecar)
        ai_dir = item_dir / "ai"
        ai_dir.mkdir(parents=True, exist_ok=True)
        if histogram:
            atomic_write_json(
                ai_dir / "color_histogram.json",
                {"bins": histogram, "palette": preview_info["palette"]},
            )
        if pdf_text is not None:
            (ai_dir / "pdf_text.txt").write_text(pdf_text, encoding="utf-8")
        with engine.begin() as conn:
            conn.execute(update(items).where(items.c.id == item_id).values(**values))
            if histogram:
                conn.execute(
                    pg_insert(item_color_histograms)
                    .values(
                        item_id=item_id,
                        bins=histogram,
                        palette=preview_info["palette"],
                    )
                    .on_conflict_do_update(
                        index_elements=["item_id"],
                        set_={"bins": histogram, "palette": preview_info["palette"]},
                    )
                )
            if pdf_text is not None:
                conn.execute(
                    pg_insert(item_text)
                    .values(id=new_ulid(), item_id=item_id, kind="pdf", body=pdf_text)
                    .on_conflict_do_update(
                        index_elements=["item_id", "kind"], set_={"body": pdf_text}
                    )
                )

    mutate_item_meta_first(
        item_dir,
        _mutate,
        _project,
        library=Path(library_path),
        db_seq=lambda: _item_db_seq(engine, item_id),
    )


def _set_preview_status(
    engine: Engine, library_path: Path, item_id: str, status: str, *, missing_ok: bool = False
) -> None:
    """Set preview_status in fresh meta (in-lock mutate) and project with seq."""
    with engine.connect() as conn:
        row = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).mappings().first()
    if row is None:
        if missing_ok:
            return
        raise PreviewError(f"item {item_id} not found")
    item_dir = item_dir_for(library_path, str(row["sha256"]), item_id)

    def _mutate(meta: dict) -> bool:
        """Stamp the status on the fresh meta; abort when meta.json is absent."""
        if "id" not in meta:
            return False
        meta["preview_status"] = status
        return True

    def _project(meta: dict) -> None:
        """Projection update (with meta_seq), run after meta.json lands (S5)."""
        with engine.begin() as conn:
            conn.execute(
                update(items)
                .where(items.c.id == item_id)
                .values(preview_status=status, meta_seq=int(meta["meta_seq"]))
            )

    mutate_item_meta_first(
        item_dir,
        _mutate,
        _project,
        library=Path(library_path),
        db_seq=lambda: _item_db_seq(engine, item_id),
    )


def _mark_preview_failed(engine: Engine, library_path: Path, item_id: str) -> None:
    """Best-effort preview_status=failed in meta.json and the projection."""
    with contextlib.suppress(Exception):  # the job error below is the real signal
        _set_preview_status(engine, library_path, item_id, "failed", missing_ok=True)


def _set_preview_pending(engine: Engine, library_path: Path, item_id: str) -> None:
    """Set preview_status=pending in meta.json and the projection."""
    with engine.connect() as conn:
        row = conn.execute(select(items.c.sha256).where(items.c.id == item_id)).mappings().first()
    if row is None:
        return
    _set_preview_status(engine, library_path, item_id, "pending", missing_ok=True)


def retry_preview(engine: Engine, library_path: Path, item_id: str) -> Any:
    """Re-queue preview generation for a failed Item; returns the new job.

    Missing Item raises `PreviewNotFoundError`; a non-failed status
    (pending incl. already queued/running, done, skipped) or a trashed
    Item raises `PreviewNotRetryableError` (#32 HTTP mapping relies on
    the split). The pending flip is meta-first under the Item lock.
    """
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(items.c.preview_status, items.c.deleted_at).where(items.c.id == item_id)
            )
            .mappings()
            .first()
        )
    if row is None:
        raise PreviewNotFoundError(f"item {item_id} not found")
    if row["deleted_at"] is not None:
        raise PreviewNotRetryableError(f"item {item_id} is trashed; preview is not retryable")
    if row["preview_status"] != "failed":
        raise PreviewNotRetryableError(
            f"item {item_id} preview_status {row['preview_status']!r} is not retryable"
        )
    _set_preview_pending(engine, library_path, item_id)
    return enqueue_job(engine, "preview", item_id=item_id)


# --- histogram backfill (#27, sidecar-only) -----------------------------------


@dataclass
class BackfillResult:
    """Outcome counts for one `backfill_histograms` pass."""

    scanned: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped_no_sidecar: int = 0
    bins_dropped: int = 0
    errors: list[str] = dataclass_field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable counts for the CLI verb."""
        return {
            "scanned": self.scanned,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped_no_sidecar": self.skipped_no_sidecar,
            "bins_dropped": self.bins_dropped,
            "errors": list(self.errors),
        }


def _disk_meta_seq(meta: dict) -> int:
    """meta_seq of a meta dict; missing/invalid reads 0."""
    try:
        return int(meta.get("meta_seq") or 0)
    except (TypeError, ValueError):
        return 0


def _backfill_one(
    engine: Engine, library_path: Path, item_id: str, sha256: str, result: BackfillResult
) -> None:
    """Recompute one Item's filtered histogram + palette from its sidecar.

    The ai/color_histogram.json sidecar is the only source (no preview-child
    respawn, DB bins are never read as input); DB rows whose Item has no
    sidecar are reported skipped by the caller-visible counter. All writes
    happen under the per-Item lock, meta.json first when the palette (the
    only histogram-derived meta field) actually changes — a bins-only
    correction leaves meta/meta_seq untouched, and a fully current Item is
    a no-op (idempotent second run).
    """
    item_dir = item_dir_for(library_path, sha256, item_id)
    ai_dir = item_dir / "ai"
    sidecar_path = ai_dir / "color_histogram.json"
    if not sidecar_path.is_file():
        result.skipped_no_sidecar += 1
        return
    with item_lock(library_path, item_id):
        try:
            raw: Any = json.loads(sidecar_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result.errors.append(f"{item_id}: unreadable color histogram sidecar: {exc}")
            return
        bins_in = raw.get("bins") if isinstance(raw, dict) else None
        if not isinstance(bins_in, list) or not bins_in:
            result.errors.append(f"{item_id}: color histogram sidecar has no bins")
            return
        try:
            new_bins = filter_histogram_bins(bins_in)
            new_palette = kmeans_palette(new_bins, max_colors=PALETTE_MAX_COLORS)
        except (KeyError, TypeError, ValueError) as exc:
            result.errors.append(f"{item_id}: malformed histogram bins: {exc}")
            return
        if not new_bins:
            result.errors.append(f"{item_id}: color histogram filtered to empty")
            return
        try:
            meta: dict = json.loads((item_dir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result.errors.append(f"{item_id}: unreadable meta.json: {exc}")
            return
        if "id" not in meta:
            result.errors.append(f"{item_id}: meta.json missing id")
            return
        meta_palette = ((meta.get("media") or {}).get("preview") or {}).get("palette")
        preview_path = item_dir / "preview.json"
        preview: dict[str, Any] | None = None
        if preview_path.is_file():
            try:
                parsed_preview: Any = json.loads(preview_path.read_text(encoding="utf-8"))
                preview = parsed_preview if isinstance(parsed_preview, dict) else None
            except (OSError, ValueError):
                preview = None
        with engine.connect() as conn:
            db_row = (
                conn.execute(
                    select(item_color_histograms.c.bins, item_color_histograms.c.palette).where(
                        item_color_histograms.c.item_id == item_id
                    )
                )
                .mappings()
                .first()
            )
        with engine.connect() as conn:
            seq_row = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar()
        db_seq = int(seq_row or 0)
        changed = (
            raw.get("bins") != new_bins
            or raw.get("palette") != new_palette
            or db_row is None
            or list(db_row["bins"]) != new_bins
            or list(db_row["palette"]) != new_palette
            or meta_palette != new_palette
            or preview is None
            or preview.get("palette") != new_palette
            or preview.get("color_histogram") != new_bins
        )
        if not changed:
            result.unchanged += 1
            return
        result.bins_dropped += len(bins_in) - len(new_bins)
        palette_changed = meta_palette != new_palette
        new_seq: int | None = None
        if palette_changed:
            new_seq = max(_disk_meta_seq(meta), db_seq) + 1
            meta_media = dict(meta.get("media") or {})
            preview_info = dict(meta_media.get("preview") or {})
            preview_info["palette"] = new_palette
            meta_media["preview"] = preview_info
            meta["media"] = meta_media
            meta["meta_seq"] = new_seq
            atomic_write_json(item_dir / "meta.json", meta)
        atomic_write_json(sidecar_path, {"bins": new_bins, "palette": new_palette})
        if preview is None:
            preview = {
                "derivatives": [],
                "palette": new_palette,
                "phash": None,
                "color_histogram": new_bins,
            }
        else:
            preview["palette"] = new_palette
            preview["color_histogram"] = new_bins
        atomic_write_json(preview_path, preview)
        with engine.begin() as conn:
            if palette_changed:
                conn.execute(
                    update(items)
                    .where(items.c.id == item_id)
                    .values(media=meta.get("media") or {}, meta_seq=new_seq)
                )
            conn.execute(
                pg_insert(item_color_histograms)
                .values(item_id=item_id, bins=new_bins, palette=new_palette)
                .on_conflict_do_update(
                    index_elements=["item_id"],
                    set_={"bins": new_bins, "palette": new_palette},
                )
            )
        result.updated += 1


def backfill_histograms(
    engine: Engine,
    library_path: Path,
    *,
    limit: int | None = None,
    item_id: str | None = None,
) -> BackfillResult:
    """Recompute stored histograms from sidecars only (no child respawns).

    Applies the 2% filter + k-means palette (#27) to each Item's
    ai/color_histogram.json bins, then writes the sidecar, preview.json,
    the `item_color_histograms` DB row, and the meta palette (under the
    per-Item lock; meta_seq bumps only when the palette changes).
    Resumable/idempotent: current Items count as unchanged and are not
    rewritten. Honest limit: bins the pre-fix 512 cap already dropped were
    never stored, so backfill corrects palette/filter only — it cannot
    (and does not claim to) recover them. `limit` caps scanned Items;
    Items are scanned in id order.
    """
    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")
    library_path = Path(library_path)
    result = BackfillResult()
    with engine.connect() as conn:
        query = select(items.c.id, items.c.sha256).order_by(items.c.id)
        if item_id is not None:
            query = query.where(items.c.id == item_id)
        rows = conn.execute(query).all()
    if item_id is not None and not rows:
        result.errors.append(f"{item_id}: item not found")
        return result
    if limit is not None:
        rows = rows[:limit]
    for row_id, row_sha in rows:
        result.scanned += 1
        _backfill_one(engine, library_path, str(row_id), str(row_sha), result)
    return result


# --- thumb128 backfill (#47 follow-up, legacy Items) --------------------------


@dataclass
class ThumbBackfillResult:
    """Outcome counts for one `backfill_thumbs` pass."""

    scanned: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped_no_source: int = 0
    errors: list[str] = dataclass_field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable counts for the CLI verb."""
        return {
            "scanned": self.scanned,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped_no_source": self.skipped_no_source,
            "errors": list(self.errors),
        }


def _insert_thumb128(names: list[str]) -> list[str]:
    """Derivative inventory with thumb128.webp before thumb256 (appended if absent)."""
    if "thumb128.webp" in names:
        return list(names)
    out = list(names)
    if "thumb256.webp" in out:
        out.insert(out.index("thumb256.webp"), "thumb128.webp")
    else:
        out.append("thumb128.webp")
    return out


def _write_thumb128(source: Path, dest: Path) -> None:
    """Resize thumb256 -> thumb128 WebP via tmp+rename (never upscales)."""
    from PIL import Image

    tmp = dest.parent / f".{dest.name}.tmp-{os.getpid()}"
    try:
        with Image.open(source) as image:
            image.load()
            image.thumbnail((128, 128), Image.Resampling.LANCZOS)
            image.save(tmp, "WEBP", quality=WEBP_QUALITY, method=4)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _backfill_thumb_one(
    engine: Engine, library_path: Path, item_id: str, sha256: str, result: ThumbBackfillResult
) -> None:
    """Derive one Item's missing thumb128.webp from its thumb256.webp.

    All writes happen under the per-Item lock: the derivative file first
    (atomic tmp+rename), then meta.json's preview inventory (meta_seq
    bumped, DB projection after), then preview.json's inventory — an
    interrupted run simply re-derives/reconciles on the next pass.
    Items without a thumb256 source (SVG, pending/skipped previews) are
    skipped, never errors; a corrupt source is a per-Item error.
    """
    item_dir = item_dir_for(library_path, sha256, item_id)
    dest = item_dir / "thumb128.webp"
    with item_lock(library_path, item_id):
        needs_file = not dest.is_file()
        if needs_file and not (item_dir / "thumb256.webp").is_file():
            result.skipped_no_source += 1
            return
        try:
            meta: dict = json.loads((item_dir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result.errors.append(f"{item_id}: unreadable meta.json: {exc}")
            return
        if "id" not in meta:
            result.errors.append(f"{item_id}: meta.json missing id")
            return
        preview_info = (meta.get("media") or {}).get("preview") or {}
        meta_derivatives = preview_info.get("derivatives")
        meta_changed = (
            isinstance(meta_derivatives, list) and "thumb128.webp" not in meta_derivatives
        )
        preview_path = item_dir / "preview.json"
        preview: dict[str, Any] | None = None
        preview_exists = preview_path.is_file()
        if preview_exists:
            try:
                parsed: Any = json.loads(preview_path.read_text(encoding="utf-8"))
                preview = parsed if isinstance(parsed, dict) else None
            except (OSError, ValueError):
                preview = None
        preview_derivatives = preview.get("derivatives") if preview else None
        preview_changed = (
            isinstance(preview_derivatives, list) and "thumb128.webp" not in preview_derivatives
        )
        preview_missing = preview is None and not preview_exists
        if not needs_file and not meta_changed and not preview_changed and not preview_missing:
            result.unchanged += 1
            return
        if needs_file:
            try:
                _write_thumb128(item_dir / "thumb256.webp", dest)
            except Exception as exc:  # noqa: BLE001 - per-Item errors never abort the pass
                result.errors.append(f"{item_id}: cannot derive thumb128: {exc}")
                return
        new_seq: int | None = None
        if meta_changed:
            assert isinstance(meta_derivatives, list)
            with engine.connect() as conn:
                seq_row = conn.execute(
                    select(items.c.meta_seq).where(items.c.id == item_id)
                ).scalar()
            new_seq = max(_disk_meta_seq(meta), int(seq_row or 0)) + 1
            meta_media = dict(meta.get("media") or {})
            new_preview_info = dict(preview_info)
            new_preview_info["derivatives"] = _insert_thumb128(meta_derivatives)
            meta_media["preview"] = new_preview_info
            meta["media"] = meta_media
            meta["meta_seq"] = new_seq
            atomic_write_json(item_dir / "meta.json", meta)
        if preview is not None:
            if preview_changed:
                assert isinstance(preview_derivatives, list)
                preview["derivatives"] = _insert_thumb128(preview_derivatives)
                atomic_write_json(preview_path, preview)
        elif preview_missing:
            base = meta_derivatives if isinstance(meta_derivatives, list) else []
            atomic_write_json(
                preview_path,
                {
                    "derivatives": _insert_thumb128(base),
                    "palette": list(preview_info.get("palette") or []),
                    "phash": preview_info.get("phash"),
                },
            )
        if meta_changed:
            with engine.begin() as conn:
                conn.execute(
                    update(items)
                    .where(items.c.id == item_id)
                    .values(media=meta.get("media") or {}, meta_seq=new_seq)
                )
        result.updated += 1


def backfill_thumbs(
    engine: Engine,
    library_path: Path,
    *,
    limit: int | None = None,
    item_id: str | None = None,
) -> ThumbBackfillResult:
    """Generate missing thumb128.webp derivatives from existing thumb256 files.

    The thumb128 tier landed with #47 for new previews; Items previewed
    before it have no thumb128.webp, so the gallery's smallest tiles 404
    and fall back upward. This pass resizes each legacy Item's thumb256
    in-process (never upscales), then reconciles the derivative
    inventories in meta.json (meta_seq + DB projection) and preview.json,
    all under the per-Item lock. Idempotent: Items already carrying the
    file (and inventories) count unchanged and are not rewritten.
    `limit` caps scanned Items; Items are scanned in id order.
    """
    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")
    library_path = Path(library_path)
    result = ThumbBackfillResult()
    with engine.connect() as conn:
        query = select(items.c.id, items.c.sha256).order_by(items.c.id)
        if item_id is not None:
            query = query.where(items.c.id == item_id)
        rows = conn.execute(query).all()
    if item_id is not None and not rows:
        result.errors.append(f"{item_id}: item not found")
        return result
    if limit is not None:
        rows = rows[:limit]
    for row_id, row_sha in rows:
        result.scanned += 1
        _backfill_thumb_one(engine, library_path, str(row_id), str(row_sha), result)
    return result


# --- jobs handler -------------------------------------------------------------

_OriginalRequest = Callable[[Engine, Path, str], dict[str, Any]]


def _run_child(
    engine: Engine,
    library_path: Path,
    item_id: str,
    caps: PreviewCaps,
    row: dict,
) -> dict[str, Any]:
    """Invoke the generation child for one Item and parse its JSON result."""
    item_dir = item_dir_for(library_path, str(row["sha256"]), item_id)
    ext = str(row["ext"])
    kind = str((row.get("media") or {}).get("kind", ""))
    argv = [
        sys.executable,
        "-m",
        "nagame.preview_child",
        "--item-dir",
        str(item_dir),
        "--ext",
        ext,
        "--kind",
        kind,
    ]
    result = run_capped(argv, caps)
    if result.timed_out:
        raise PreviewError(
            f"preview child timed out after {caps.timeout_seconds:.0f}s for item {item_id}"
        )
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else ""
        raise PreviewError(f"preview child exited {result.returncode}: {detail}")
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            parsed: dict[str, Any] = json.loads(line)
            return parsed
    raise PreviewError(f"preview child produced no result for item {item_id}")


def make_preview_handler(
    engine: Engine,
    library_path: Path,
    *,
    caps: PreviewCaps | None = None,
) -> Callable[[JobRecord], None]:
    """Build the jobs handler for kind=preview bound to engine/library."""
    caps = caps if caps is not None else PreviewCaps()
    library_path = Path(library_path)

    def handle(job: JobRecord) -> None:
        """Generate derivatives for the job's Item in a capped child."""
        item_id = job.item_id or job.payload.get("item_id")
        if not item_id:
            raise PreviewError(f"preview job {job.id} has no item_id")
        item_id = str(item_id)
        with engine.connect() as conn:
            row = conn.execute(select(items).where(items.c.id == item_id)).mappings().first()
        if row is None:
            raise PreviewError(f"item {item_id} not found")
        row = dict(row)
        media = row.get("media") or {}
        if row["preview_status"] == "skipped" or media.get("previewable") is False:
            return  # download-only/icon Items never generate previews
        item_dir = item_dir_for(library_path, str(row["sha256"]), item_id)
        originals = sorted(item_dir.glob("original.*"))
        if not originals:
            _mark_preview_failed(engine, library_path, item_id)
            raise PreviewError(f"original file for item {item_id} not found")
        try:
            result = _run_child(engine, library_path, item_id, caps, row)
        except PreviewError:
            _mark_preview_failed(engine, library_path, item_id)
            raise
        _apply_preview_result(engine, library_path, item_id, result)

    return handle


def register_preview_handler(
    engine: Engine,
    library_path: Path,
    *,
    caps: PreviewCaps | None = None,
) -> Callable[[JobRecord], None]:
    """Register (replacing any stub) the preview handler in HANDLERS."""
    handler = make_preview_handler(engine, library_path, caps=caps)
    register_handler("preview", handler)
    return handler
