"""Preview pipeline seam: derivatives, ThumbHash, SVG sanitation, caps.

Real Postgres + temporary library (see conftest). Media fixtures are
generated for real: Pillow images (incl. animated GIF, 50MP progressive
JPEG), ffmpeg video, Pillow PDF. Ingest writes the Item + preview job;
the registered preview handler (capped child process) fills derivatives
and moves `preview_status` pending -> done/failed.
"""

import base64
import json
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import Engine, select, text

from nagame.ingest import execute_import
from nagame.jobs import HANDLERS, enqueue_job, get_job, process_next
from nagame.preview import (
    PREVIEW_TIMEOUT_SECONDS,
    SVG_CONTENT_SECURITY_POLICY,
    PreviewCaps,
    PreviewError,
    PreviewNotFoundError,
    PreviewNotRetryableError,
    compute_phash,
    make_preview_handler,
    register_preview_handler,
    retry_preview,
    run_capped,
    sanitize_svg,
    svg_serve_headers,
    thumbhash_rgba,
)
from nagame.store import item_dir_for
from nagame.tables import items, jobs

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
HAS_POPPLER = shutil.which("pdftoppm") is not None


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> Iterator[None]:
    """Truncate item/job tables between tests."""
    with migrated_engine.begin() as conn:
        conn.execute(text("TRUNCATE jobs, items RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture()
def preserve_handlers() -> Iterator[None]:
    """Restore the global HANDLERS registry after registration tests."""
    snapshot = dict(HANDLERS)
    yield
    HANDLERS.clear()
    HANDLERS.update(snapshot)


def gradient_image(
    size: tuple[int, int], color: tuple[int, int, int] = (220, 30, 30)
) -> Image.Image:
    """Solid-left / blue-corner test image (dominant color is `color`)."""
    img = Image.new("RGB", size, color)
    img.paste(Image.new("RGB", (size[0] // 4, size[1] // 4), (30, 30, 220)), (0, 0))
    return img


def ingest_file(engine: Engine, library: Path, source: Path) -> str:
    """Ingest one source file; return the new Item ULID."""
    execute_import(source, library, engine)
    with engine.connect() as conn:
        row = (
            conn.execute(select(items.c.id).order_by(items.c.id.desc()).limit(1)).mappings().first()
        )
    assert row is not None
    return str(row["id"])


def item_row(engine: Engine, item_id: str) -> dict:
    """Fresh DB projection row for one Item."""
    with engine.connect() as conn:
        row = conn.execute(select(items).where(items.c.id == item_id)).mappings().first()
    assert row is not None
    return dict(row)


def item_meta(library: Path, row: dict) -> dict:
    """meta.json truth for one Item."""
    return json.loads((item_dir_for(library, row["sha256"], row["id"]) / "meta.json").read_text())


def drain(engine: Engine, library: Path, caps: PreviewCaps | None = None) -> dict:
    """Run preview jobs to completion/failure; return the last job record."""
    handler = make_preview_handler(engine, library, caps=caps)
    now = datetime.now(UTC)
    record = None
    for _ in range(6):
        record = process_next(
            engine,
            "light",
            "preview-test",
            handlers={"preview": handler},
            now=now,
            backoff_base_seconds=0.01,
        )
        assert record is not None
        if record.state == "done" or record.run_after is None:
            break
        now = record.run_after
    assert record is not None
    return {
        "id": record.id,
        "state": record.state,
        "attempts": record.attempts,
        "last_error": record.last_error,
    }


def derivative_dims(path: Path) -> tuple[int, int]:
    """(width, height) of a derivative file, asserting it is WebP."""
    with Image.open(path) as img:
        assert img.format == "WEBP"
        return img.size


# --- ThumbHash: expected bytes from evanw/thumbhash reference encoder (JS) ---


def solid_rgba(w: int, h: int, px: list[int]) -> bytes:
    """Tile one RGBA pixel over a w*h image."""
    return bytes(px) * (w * h)


def test_thumbhash_matches_reference_vectors() -> None:
    """Encoder matches the official ThumbHash JS on solid/gradient/alpha."""
    assert thumbhash_rgba(4, 4, solid_rgba(4, 4, [255, 0, 0, 255])) == bytes(
        [
            213,
            251,
            3,
            7,
            0,
            89,
            85,
            47,
            136,
            136,
            136,
            134,
            120,
            88,
            135,
            87,
            136,
            127,
            129,
            97,
            8,
            24,
            134,
            0,
        ]
    )
    grad = bytes(v for y in range(6) for x in range(8) for v in (x * 30, y * 40, 128, 255))
    assert thumbhash_rgba(8, 6, grad) == bytes(
        [
            27,
            7,
            10,
            53,
            152,
            112,
            135,
            119,
            112,
            120,
            120,
            135,
            120,
            120,
            136,
            135,
            112,
            112,
            7,
            247,
            136,
        ]
    )
    # Non-constant alpha image: a constant-luma fixture makes AC terms pure
    # float-noise (scale ~1e-18), which legitimately differs across libm.
    alpha = bytes(
        v
        for y in range(5)
        for x in range(5)
        for v in (x * 40, y * 50, 100 + x * 10 + y * 5, x * 25 + y * 35)
    )
    assert thumbhash_rgba(5, 5, alpha) == bytes(
        [
            94,
            183,
            133,
            21,
            10,
            39,
            160,
            135,
            192,
            136,
            139,
            119,
            136,
            148,
            176,
            27,
            249,
            88,
            114,
            119,
            128,
            136,
            135,
            120,
            120,
        ]
    )
    with pytest.raises(ValueError, match="100"):
        thumbhash_rgba(101, 1, solid_rgba(101, 1, [0, 0, 0, 255]))


def test_phash_is_stable_and_discriminating() -> None:
    """Same pixels -> same phash; different composition -> different phash."""
    a = compute_phash(gradient_image((64, 64)))
    assert a == compute_phash(gradient_image((64, 64)))
    assert re.fullmatch(r"[0-9a-f]{16}", a)
    flipped = gradient_image((64, 64)).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    assert compute_phash(flipped) != a


# --- SVG sanitation (pure) ---


def _svg(body: str, attrs: str = "") -> str:
    """One adversarial SVG payload with the standard namespace."""
    extra = f" {attrs}" if attrs else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg"{extra}>{body}</svg>'


EVIL_SVGS = [
    _svg("<script>alert(1)</script><rect width='9' height='9'/>"),
    _svg("<rect width='9' height='9'/>", 'onload="alert(1)"'),
    _svg("<a href='javascript:alert(1)'><rect width='9' height='9'/></a>"),
    _svg("<image href='https://evil.example/x.png'/>"),
    _svg("<image href='//evil.example/x.png'/>"),
    _svg("<foreignObject><body>hi</body></foreignObject>"),
    _svg("<style>@import 'https://evil.example/x.css';</style><rect width='9' height='9'/>"),
    _svg("<rect width='9' height='9' style='fill:url(https://evil.example/g)'/>"),
    _svg("<use href='https://evil.example/s.svg#x'/>"),
    _svg("<set attributeName='href' to='javascript:alert(1)'/>", 'onmouseover="x()"'),
]


@pytest.mark.parametrize("payload", EVIL_SVGS)
def test_sanitize_svg_neutralizes_adversarial_payloads(payload: str) -> None:
    """Sample set: no script, handlers, javascript:/external refs survive."""
    out = sanitize_svg(payload)
    ET.fromstring(out)  # still well-formed
    lowered = out.lower()
    for needle in (
        "<script",
        "javascript:",
        "evil.example",
        "foreignobject",
        "@import",
        "onload",
        "onmouseover",
    ):
        assert needle not in lowered, needle
    assert not re.search(r"\bon\w+\s*=", out, flags=re.IGNORECASE)


def test_sanitize_svg_keeps_benign_shapes_and_internal_refs() -> None:
    """Benign SVG survives: shapes, fills, fragment <use>, data: images."""
    payload = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50">'
        '<defs><rect id="r" width="10" height="10" fill="#123456"/></defs>'
        '<use href="#r" x="5"/><circle cx="9" cy="9" r="4"/>'
        '<image href="data:image/png;base64,iVBORw0KGgo=" width="5" height="5"/></svg>'
    )
    out = sanitize_svg(payload)
    root = ET.fromstring(out)
    assert root.tag.endswith("svg")
    assert 'fill="#123456"' in out
    assert 'href="#r"' in out
    assert "data:image/png" in out


def test_sanitize_svg_rejects_entity_and_malformed() -> None:
    """DOCTYPE ENTITY (XXE/billion-laughs surface) and junk are rejected."""
    with pytest.raises(ValueError, match="ENTITY|entity"):
        sanitize_svg(
            '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            '<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'
        )
    with pytest.raises(ValueError):
        sanitize_svg("<svg><unclosed>")


def test_svg_serve_headers_are_sandboxed() -> None:
    """#12 media endpoints serve sanitized SVG with the sandbox CSP."""
    headers = svg_serve_headers()
    assert headers["Content-Security-Policy"] == SVG_CONTENT_SECURITY_POLICY
    assert "sandbox" in headers["Content-Security-Policy"]
    assert "'none'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"


# --- subprocess caps ---


def test_capped_child_timeout_kills_only_the_child(tmp_path: Path) -> None:
    """A sleeper child is process-group-killed at timeout; parent survives."""
    started = time.monotonic()
    result = run_capped(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        PreviewCaps(timeout_seconds=1.0, memory_bytes=256 * 1024 * 1024),
    )
    assert time.monotonic() - started < 10
    assert result.timed_out
    assert result.returncode != 0


def test_capped_child_memory_cap_fails_fast_not_hangs() -> None:
    """A child allocating far beyond the cap dies instead of ballooning."""
    result = run_capped(
        [sys.executable, "-c", "x = bytearray(2 * 1024 * 1024 * 1024); print(len(x))"],
        PreviewCaps(timeout_seconds=20.0, memory_bytes=256 * 1024 * 1024),
    )
    assert not result.timed_out
    assert result.returncode != 0


def test_capped_child_success_returns_stdout() -> None:
    """A well-behaved child exits 0 with stdout intact."""
    result = run_capped([sys.executable, "-c", "print('hello')"], PreviewCaps())
    assert result.returncode == 0
    assert "hello" in result.stdout


# --- image derivatives through ingest + jobs ---


def test_image_derivatives_and_status_transitions(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """JPEG: WebP tiers + preview exist, status done, thumbhash/palette/phash stored."""
    src = tmp_path / "photo.jpg"
    gradient_image((1200, 800)).save(src, quality=90)
    original_hash = src.read_bytes()
    item_id = ingest_file(migrated_engine, library_path, src)
    row = item_row(migrated_engine, item_id)
    assert row["preview_status"] == "pending"

    assert drain(migrated_engine, library_path)["state"] == "done"

    row = item_row(migrated_engine, item_id)
    meta = item_meta(library_path, row)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert (item_dir / "original.jpg").read_bytes() == original_hash  # never rewritten

    for tier, expected_long in ((128, 128), (256, 256), (512, 512), (1024, 1024)):
        size = derivative_dims(item_dir / f"thumb{tier}.webp")
        assert max(size) == expected_long
    assert max(derivative_dims(item_dir / "preview.webp")) == 1200  # no upscale past original

    assert row["preview_status"] == "done" and meta["preview_status"] == "done"
    assert row["thumbhash"] and len(base64.b64decode(row["thumbhash"])) >= 5
    assert meta["thumbhash"] == row["thumbhash"]

    sidecar = json.loads((item_dir / "preview.json").read_text())
    palette = sidecar["palette"]
    assert 1 <= len(palette) <= 8
    assert all(re.fullmatch(r"#[0-9a-f]{6}", c) for c in palette)
    r, g, b = (int(palette[0][i : i + 2], 16) for i in (1, 3, 5))
    assert r > g and r > b  # dominant swatch is the red field
    assert re.fullmatch(r"[0-9a-f]{16}", sidecar["phash"])
    assert meta["media"]["preview"]["palette"] == palette
    assert sorted(sidecar["derivatives"]) == sorted(
        [
            "thumb128.webp",
            "thumb256.webp",
            "thumb512.webp",
            "thumb1024.webp",
            "preview.webp",
            "preview.json",
        ]
    )


def test_tiny_image_never_upscaled(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """80px source: tiers are at most the original long edge."""
    src = tmp_path / "tiny.png"
    gradient_image((80, 60), (10, 200, 10)).save(src)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert max(derivative_dims(item_dir / "thumb1024.webp")) == 80
    assert row["thumbhash"]


def test_animated_gif_uses_first_frame(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Animated GIF ingests; derivatives come from frame 1."""
    src = tmp_path / "anim.gif"
    frames = [Image.new("RGB", (300, 200), c) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    frames[0].save(src, save_all=True, append_images=frames[1:])
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    with Image.open(item_dir / "preview.webp") as preview:
        pixel = preview.convert("RGB").getpixel((150, 100))
        assert isinstance(pixel, tuple)
        r = pixel[0]
    assert r > 200  # red first frame, not green/blue


def test_heic_and_avif_derivatives(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """HEIC (pillow-heif) and AVIF produce the same WebP derivative set."""
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    for name, fmt in (("shot.heic", "HEIF"), ("shot.avif", "AVIF")):
        with migrated_engine.begin() as conn:
            conn.execute(text("TRUNCATE jobs, items RESTART IDENTITY CASCADE"))
        src = tmp_path / name
        try:
            gradient_image((400, 300)).save(src, format=fmt)
        except Exception:  # noqa: BLE001 - encoder availability is environmental
            pytest.skip(f"{fmt} encoder unavailable in this environment")
        item_id = ingest_file(migrated_engine, library_path, src)
        assert drain(migrated_engine, library_path)["state"] == "done", name
        row = item_row(migrated_engine, item_id)
        item_dir = item_dir_for(library_path, row["sha256"], item_id)
        assert (item_dir / "preview.webp").is_file()


# 64x48 solid-red JPEG XL codestream (ffmpeg libjxl encoder output).
_TINY_JXL_B64 = (
    "/wrLBgATiAIAEAG1nyAAABUqo4wbvJzr+fJDh8W0jesMbbVtYQljs70wSAiAC8kjL8Z41xBWAgO"
    "DBE+Lo8jlAsIAEAXCHPY28iCA33glCQ=="
)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed (JXL still fallback)")
def test_jxl_derivatives_via_ffmpeg_fallback(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """JXL: Pillow cannot decode it; the child falls back to an ffmpeg still."""
    src = tmp_path / "tiny.jxl"
    src.write_bytes(base64.b64decode(_TINY_JXL_B64))
    item_id = ingest_file(migrated_engine, library_path, src)
    row = item_row(migrated_engine, item_id)
    assert row["ext"] == "jxl" and row["preview_status"] == "pending"
    assert drain(migrated_engine, library_path)["state"] == "done"
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert derivative_dims(item_dir / "preview.webp") == (64, 48)


# --- video / PDF ---


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_video_poster_sprite_and_duration(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """MP4: poster @10% + scrub sprite without transcoding the original."""
    src = tmp_path / "clip.mp4"
    subprocess.run(
        [  # noqa: S603 - fixed argv, test-generated media
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=10:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
        timeout=60,
    )
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    meta = item_meta(library_path, row)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    for name in ("poster.webp", "sprite.webp", "thumb256.webp", "thumb512.webp"):
        assert (item_dir / name).is_file(), name
    assert derivative_dims(item_dir / "poster.webp") == (320, 240)
    sprite_w, sprite_h = derivative_dims(item_dir / "sprite.webp")
    assert sprite_w >= 5 * 256 - 64 and sprite_h > 100  # multi-cell sheet
    assert row["duration_ms"] is not None and 1500 <= row["duration_ms"] <= 2500
    assert meta["duration_ms"] == row["duration_ms"]
    assert row["thumbhash"]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_avi_ingest_enqueues_preview_and_derives_poster(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """ffmpeg-generated AVI: sniffed video, previewable, poster derivative."""
    src = tmp_path / "clip.avi"
    subprocess.run(
        [  # noqa: S603 - fixed argv, test-generated media
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=10:duration=1",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
        timeout=60,
    )
    header = src.read_bytes()[:12]
    assert header[:4] == b"RIFF" and header[8:12] == b"AVI "
    item_id = ingest_file(migrated_engine, library_path, src)
    row = item_row(migrated_engine, item_id)
    assert (row["ext"], row["mime"]) == ("avi", "video/x-msvideo")
    assert item_meta(library_path, row)["media"]["kind"] == "video"
    assert row["preview_status"] == "pending"
    assert drain(migrated_engine, library_path)["state"] == "done"
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert derivative_dims(item_dir / "poster.webp") == (320, 240)


@pytest.mark.skipif(not HAS_POPPLER, reason="pdftoppm not installed")
def test_pdf_page_one_raster_derivatives(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """PDF: page-1 raster drives preview + thumbs."""
    src = tmp_path / "doc.pdf"
    gradient_image((600, 400)).save(src, "PDF", resolution=100.0)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert derivative_dims(item_dir / "preview.webp")[0] > 0
    assert (item_dir / "thumb512.webp").is_file()


def _write_huge_pdf(path: Path) -> None:
    """30-page PDF; each page is a 3000px-long-edge raster at 150dpi."""
    page = gradient_image((3000, 2000))
    page.save(path, "PDF", resolution=150.0, save_all=True, append_images=[page] * 29)


@pytest.mark.skipif(not HAS_POPPLER, reason="pdftoppm not installed")
def test_huge_pdf_contained_and_queue_drains(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """30pp 3000px PDF: preview done under caps; next queued item still drains."""
    src = tmp_path / "huge.pdf"
    _write_huge_pdf(src)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    assert item_row(migrated_engine, item_id)["preview_status"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert max(derivative_dims(item_dir / "thumb512.webp")) == 512  # page-1 raster
    assert (item_dir / "preview.webp").is_file()

    nxt = tmp_path / "next.png"
    gradient_image((200, 100)).save(nxt)
    next_id = ingest_file(migrated_engine, library_path, nxt)
    assert drain(migrated_engine, library_path)["state"] == "done"  # queue survives
    assert item_row(migrated_engine, next_id)["preview_status"] == "done"


@pytest.mark.skipif(not HAS_POPPLER, reason="pdftoppm not installed")
def test_huge_pdf_starved_caps_fail_then_retry_succeeds(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Huge PDF under 32MB caps: contained failure; retry under normal caps succeeds."""
    src = tmp_path / "huge.pdf"
    _write_huge_pdf(src)
    item_id = ingest_file(migrated_engine, library_path, src)

    starved = PreviewCaps(timeout_seconds=30.0, memory_bytes=32 * 1024 * 1024)
    assert drain(migrated_engine, library_path, caps=starved)["state"] == "failed"
    assert item_row(migrated_engine, item_id)["preview_status"] == "failed"

    job = retry_preview(migrated_engine, library_path, item_id)
    assert job.state == "queued"
    assert item_row(migrated_engine, item_id)["preview_status"] == "pending"
    assert drain(migrated_engine, library_path)["state"] == "done"
    assert item_row(migrated_engine, item_id)["preview_status"] == "done"


# --- SVG through ingest ---


def test_svg_derivative_is_sanitized_original_untouched(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Ingested SVG: sanitized.svg derivative, original bytes preserved."""
    payload = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50" onload="alert(1)">'
        "<script>alert(1)</script>"
        '<rect width="100" height="50" fill="#2f6fed"/>'
        '<image href="https://evil.example/x.png"/></svg>'
    )
    src = tmp_path / "evil.svg"
    src.write_text(payload)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    meta = item_meta(library_path, row)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert (item_dir / "original.svg").read_text() == payload
    sanitized = (item_dir / "sanitized.svg").read_text()
    assert "<script" not in sanitized.lower()
    assert "evil.example" not in sanitized
    assert "onload" not in sanitized.lower()
    assert "#2f6fed" in sanitized
    assert row["preview_status"] == "done"
    assert (meta["width"], meta["height"]) == (100, 50)
    assert not (item_dir / "thumb256.webp").exists()  # SVG serves as image directly


# --- failures: corrupt files, caps, retry ---


def test_corrupt_image_fails_preview_not_ingest(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Truncated JPEG: ingest succeeds, preview lands failed (retryable)."""
    good = tmp_path / "good.jpg"
    gradient_image((400, 300)).save(good, quality=90)
    src = tmp_path / "trunc.jpg"
    src.write_bytes(good.read_bytes()[:300])  # header intact, scan data gone
    item_id = ingest_file(migrated_engine, library_path, src)
    row = item_row(migrated_engine, item_id)
    assert row["preview_status"] == "pending"

    result = drain(migrated_engine, library_path)
    assert result["state"] == "failed"
    assert result["last_error"]
    row = item_row(migrated_engine, item_id)
    assert row["preview_status"] == "failed"
    assert item_meta(library_path, row)["preview_status"] == "failed"


def test_failed_preview_requeues_cleanly_after_cap_failure(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Tiny memory cap -> failed; retry_preview requeues; normal caps succeed."""
    src = tmp_path / "photo.jpg"
    gradient_image((600, 400)).save(src, quality=90)
    item_id = ingest_file(migrated_engine, library_path, src)

    starved = PreviewCaps(timeout_seconds=30.0, memory_bytes=48 * 1024 * 1024)
    assert drain(migrated_engine, library_path, caps=starved)["state"] == "failed"
    assert item_row(migrated_engine, item_id)["preview_status"] == "failed"

    job = retry_preview(migrated_engine, library_path, item_id)
    assert job.state == "queued"
    assert item_row(migrated_engine, item_id)["preview_status"] == "pending"
    assert drain(migrated_engine, library_path)["state"] == "done"
    assert item_row(migrated_engine, item_id)["preview_status"] == "done"


def test_retry_preview_splits_not_found_from_not_retryable(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """#32: missing Item -> PreviewNotFoundError; pending/done -> NotRetryable."""
    from nagame.store import new_ulid

    with pytest.raises(PreviewNotFoundError):
        retry_preview(migrated_engine, library_path, new_ulid())
    # Both split errors stay PreviewErrors (existing callers keep catching).
    assert issubclass(PreviewNotFoundError, PreviewError)
    assert issubclass(PreviewNotRetryableError, PreviewError)

    src = tmp_path / "photo.jpg"
    gradient_image((600, 400)).save(src, quality=90)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert item_row(migrated_engine, item_id)["preview_status"] == "pending"
    with pytest.raises(PreviewNotRetryableError):
        retry_preview(migrated_engine, library_path, item_id)

    assert drain(migrated_engine, library_path)["state"] == "done"
    with pytest.raises(PreviewNotRetryableError):
        retry_preview(migrated_engine, library_path, item_id)


def test_50mp_progressive_jpeg_contained_and_queue_drains(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """50MP progressive JPEG under caps: contained, host survives, next job runs."""
    src = tmp_path / "huge.jpg"
    small = gradient_image((1000, 781))
    small.resize((8000, 6250), Image.Resampling.BICUBIC).save(src, progressive=True, quality=80)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert derivative_dims(item_dir / "thumb512.webp") == (512, 400)

    nxt = tmp_path / "next.png"
    gradient_image((200, 100)).save(nxt)
    ingest_file(migrated_engine, library_path, nxt)
    assert drain(migrated_engine, library_path)["state"] == "done"  # queue still drains


def test_download_only_skips_preview(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """PSD/zip-class items: skipped at ingest, no preview job enqueued."""
    src = tmp_path / "design.psd"
    src.write_bytes(b"8BPS" + b"\x00" * 64)
    item_id = ingest_file(migrated_engine, library_path, src)
    row = item_row(migrated_engine, item_id)
    assert row["preview_status"] == "skipped"
    with migrated_engine.connect() as conn:
        assert conn.execute(select(jobs.c.id)).fetchall() == []


def test_register_preview_handler_replaces_registry_entry(
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
    preserve_handlers: None,
) -> None:
    """register_handler('preview', ...) is the #8 replacement path for the stub."""
    handler = register_preview_handler(migrated_engine, library_path)
    assert HANDLERS["preview"] is handler

    src = tmp_path / "photo.png"
    gradient_image((300, 200)).save(src)
    item_id = ingest_file(migrated_engine, library_path, src)
    record = process_next(migrated_engine, "light", "w1")
    assert record is not None and record.state == "done"
    assert item_row(migrated_engine, item_id)["preview_status"] == "done"


def test_preview_defaults_are_bounded() -> None:
    """Default caps: finite timeout + memory, so every child is bounded."""
    caps = PreviewCaps()
    assert 0 < caps.timeout_seconds <= 300
    assert caps.memory_bytes >= 256 * 1024 * 1024
    assert caps.timeout_seconds == PREVIEW_TIMEOUT_SECONDS


def test_missing_item_handler_fails_loudly(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """A preview job with no Item (or a vanished original) errors loudly."""
    job = enqueue_job(migrated_engine, "preview")
    handler = make_preview_handler(migrated_engine, library_path)
    record = process_next(
        migrated_engine, "light", "w1", handlers={"preview": handler}, backoff_base_seconds=0.01
    )
    assert record is not None and record.state == "queued"  # failed once, backing off
    assert record.last_error and "no item_id" in record.last_error
    assert get_job(migrated_engine, job.id).id == job.id

    with migrated_engine.begin() as conn:  # drop the anonymous job; drain the real one below
        conn.execute(text("DELETE FROM jobs"))
    src = tmp_path / "gone.png"
    gradient_image((100, 80)).save(src)
    item_id = ingest_file(migrated_engine, library_path, src)
    row = item_row(migrated_engine, item_id)
    (item_dir_for(library_path, row["sha256"], item_id) / "original.png").unlink()
    assert drain(migrated_engine, library_path)["state"] == "failed"
    assert item_row(migrated_engine, item_id)["preview_status"] == "failed"


def test_huge_pdf_header_garbage_fails_preview(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """%PDF- garbage: pdftoppm errors -> failed status, never ingest failure."""
    if not HAS_POPPLER:
        pytest.skip("pdftoppm not installed")
    src = tmp_path / "broken.pdf"
    src.write_bytes(b"%PDF-1.7\n" + b"garbage" * 512)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "failed"
    assert item_row(migrated_engine, item_id)["preview_status"] == "failed"


def test_exif_basics_backfill_taken_at_and_facets(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """P3: EXIF make/model/datetime -> media.exif + taken_at meta/DB; facets hit."""
    from nagame.search import search_items

    src = tmp_path / "with-exif.jpg"
    image = gradient_image((320, 240))
    exif = Image.Exif()
    exif[271] = "TestCam"
    exif[272] = "Model X"
    exif[274] = 1
    ifd = exif.get_ifd(0x8769)
    ifd[36867] = "2023:05:04 03:02:01"  # DateTimeOriginal
    ifd[34855] = 200  # ISO
    image.save(src, "JPEG", exif=exif)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"

    row = item_row(migrated_engine, item_id)
    meta = item_meta(library_path, row)
    assert row["media"]["exif"]["make"] == "TestCam"
    assert row["media"]["exif"]["model"] == "Model X"
    assert row["media"]["exif"]["iso"] == 200
    assert row["taken_at"] is not None and row["taken_at"].year == 2023
    assert meta["media"]["exif"]["make"] == "TestCam"
    assert meta["taken_at"] and meta["taken_at"].startswith("2023-05-04T03:02:01")

    by_date = search_items(
        migrated_engine,
        {"schema_version": 1, "all": [{"field": "date_taken", "op": "gte", "value": "2023-01-01"}]},
    )
    assert [item["id"] for item in by_date.items] == [item_id]
    by_exif = search_items(
        migrated_engine,
        {
            "schema_version": 1,
            "all": [{"field": "exif", "op": "eq", "value": {"key": "make", "value": "TestCam"}}],
        },
    )
    assert [item["id"] for item in by_exif.items] == [item_id]


def test_oklab_histogram_stored_and_palette_derived(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """P10/#27: sparse OKLab histogram sidecars + DB row; k-means palette over filtered bins."""
    src = tmp_path / "red.jpg"
    gradient_image((400, 300)).save(src, quality=90)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"

    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    ai_data = json.loads((item_dir / "ai" / "color_histogram.json").read_text())
    bins = ai_data["bins"]
    assert bins and all(set(bin_) == {"l", "a", "b", "w"} for bin_ in bins)
    assert bins == sorted(bins, key=lambda bin_: bin_["w"], reverse=True)
    # #27: JPEG edge bins under 2% mass are dropped, so the stored sum is
    # filtered mass (<=1.0, never renormalized); every surviving bin clears
    # the 0.02 line on this non-fallback fixture.
    assert all(bin_["w"] >= 0.02 for bin_ in bins)
    assert 0.9 < sum(bin_["w"] for bin_ in bins) <= 1.0
    palette = ai_data["palette"]
    assert 1 <= len(palette) <= 8
    r, g, b = (int(palette[0][i : i + 2], 16) for i in (1, 3, 5))
    assert r > g and r > b  # top-bin OKLab -> sRGB is the dominant red field
    sidecar = json.loads((item_dir / "preview.json").read_text())
    assert sidecar["color_histogram"] == bins
    assert sidecar["palette"] == palette
    with migrated_engine.connect() as conn:
        hist = conn.execute(
            select(text("bins"), text("palette")).select_from(
                text("item_color_histograms WHERE item_id = :i")
            ),
            {"i": item_id},
        ).first()
    assert hist is not None and hist.palette == palette


def _write_text_pdf(path: Path, text: str) -> None:
    """Minimal one-page PDF with a real text layer (correct xref offsets)."""
    content = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    path.write_bytes(bytes(out))


@pytest.mark.skipif(not HAS_POPPLER or shutil.which("pdftotext") is None, reason="poppler missing")
def test_pdf_text_layer_extracted_to_sidecar_and_item_text(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """P2: pdftotext layer -> ai/pdf_text.txt + item_text kind=pdf row."""
    src = tmp_path / "notes.pdf"
    _write_text_pdf(src, "nagame pdf layer hello")
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert "nagame pdf layer hello" in (item_dir / "ai" / "pdf_text.txt").read_text()
    with migrated_engine.connect() as conn:
        body = conn.execute(
            select(text("body")).select_from(text("item_text WHERE item_id = :i AND kind = 'pdf'")),
            {"i": item_id},
        ).scalar()
    assert body is not None and "nagame pdf layer hello" in body


@pytest.mark.skipif(not HAS_POPPLER, reason="pdftoppm not installed")
def test_scanned_pdf_without_text_degrades_silently(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """P2: no-text PDF previews fine; empty pdf text row, no failure."""
    src = tmp_path / "scan.pdf"
    gradient_image((600, 400)).save(src, "PDF", resolution=100.0)
    item_id = ingest_file(migrated_engine, library_path, src)
    assert drain(migrated_engine, library_path)["state"] == "done"
    row = item_row(migrated_engine, item_id)
    item_dir = item_dir_for(library_path, row["sha256"], item_id)
    assert (item_dir / "ai" / "pdf_text.txt").read_text() == ""


def _meta_seq(engine: Engine, item_id: str) -> int:
    """DB projection meta_seq for one Item."""
    with engine.connect() as conn:
        seq = conn.execute(select(items.c.meta_seq).where(items.c.id == item_id)).scalar()
    return int(seq or 0)


def _make_legacy_item(engine: Engine, library: Path, tmp_path: Path, name: str) -> tuple[str, Path]:
    """Preview-done image with thumb128 removed and unlisted (pre-#47 shape)."""
    src = tmp_path / f"{name}.jpg"
    # Vary the color so same-name fixtures never dedupe to one SHA.
    tint = (sum(name.encode()) * 37) % 200 + 20
    gradient_image((800, 600), (tint, 30, 30)).save(src, quality=90)
    item_id = ingest_file(engine, library, src)
    assert drain(engine, library)["state"] == "done"
    row = item_row(engine, item_id)
    item_dir = item_dir_for(library, row["sha256"], item_id)
    (item_dir / "thumb128.webp").unlink()
    sidecar = json.loads((item_dir / "preview.json").read_text())
    sidecar["derivatives"] = [d for d in sidecar["derivatives"] if d != "thumb128.webp"]
    (item_dir / "preview.json").write_text(json.dumps(sidecar))
    meta = json.loads((item_dir / "meta.json").read_text())
    meta["media"]["preview"]["derivatives"] = [
        d for d in meta["media"]["preview"]["derivatives"] if d != "thumb128.webp"
    ]
    (item_dir / "meta.json").write_text(json.dumps(meta))
    return item_id, item_dir


def test_backfill_thumbs_creates_thumb128_for_legacy_item_and_is_idempotent(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Legacy (no thumb128) -> resized from thumb256, inventories updated; 2nd run no-op."""
    from nagame.preview import backfill_thumbs

    item_id, item_dir = _make_legacy_item(migrated_engine, library_path, tmp_path, "legacy")
    seq_before = _meta_seq(migrated_engine, item_id)

    result = backfill_thumbs(migrated_engine, library_path, item_id=item_id)
    assert result.errors == []
    assert (result.scanned, result.updated, result.unchanged) == (1, 1, 0)
    assert derivative_dims(item_dir / "thumb128.webp")[0] == 128
    assert max(derivative_dims(item_dir / "thumb128.webp")) == 128

    sidecar = json.loads((item_dir / "preview.json").read_text())
    assert "thumb128.webp" in sidecar["derivatives"]
    meta = json.loads((item_dir / "meta.json").read_text())
    assert "thumb128.webp" in meta["media"]["preview"]["derivatives"]
    assert _meta_seq(migrated_engine, item_id) == seq_before + 1

    second = backfill_thumbs(migrated_engine, library_path, item_id=item_id)
    assert (second.scanned, second.updated, second.unchanged) == (1, 0, 1)
    assert second.errors == []
    assert _meta_seq(migrated_engine, item_id) == seq_before + 1  # idempotent: no bump


def test_backfill_thumbs_skips_svg_and_reports_per_item_errors(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """SVG (no raster source) skips cleanly; corrupt thumb256 errors without aborting."""
    from nagame.preview import backfill_thumbs

    svg_src = tmp_path / "icon.svg"
    svg_src.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 80">'
        '<rect width="100" height="80" fill="#2f6fed"/></svg>'
    )
    ingest_file(migrated_engine, library_path, svg_src)
    assert drain(migrated_engine, library_path)["state"] == "done"

    bad_id, bad_dir = _make_legacy_item(migrated_engine, library_path, tmp_path, "bad")
    (bad_dir / "thumb256.webp").write_bytes(b"not a webp")
    good_id, good_dir = _make_legacy_item(migrated_engine, library_path, tmp_path, "good")

    result = backfill_thumbs(migrated_engine, library_path)
    assert result.scanned == 3
    assert result.skipped_no_source == 1  # the SVG item
    assert result.updated == 1  # the good legacy item still processed
    assert (good_dir / "thumb128.webp").is_file()
    assert result.errors and any(bad_id in e for e in result.errors)
    assert not (bad_dir / "thumb128.webp").exists()


def test_backfill_thumbs_cli_verb_and_unknown_item(
    migrated_engine: Engine,
    library_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`nagame backfill-thumbs --item-id` prints JSON counts; unknown id exits 1."""
    from nagame.cli import main as cli_main

    item_id, item_dir = _make_legacy_item(migrated_engine, library_path, tmp_path, "cli")
    monkeypatch.setenv("DATABASE_URL", migrated_engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("LIBRARY_PATH", str(library_path))

    assert cli_main(["backfill-thumbs", "--item-id", item_id]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["updated"] == 1 and payload["errors"] == []
    assert (item_dir / "thumb128.webp").is_file()

    assert cli_main(["backfill-thumbs", "--item-id", "01NOPEITEMID000000000000"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["updated"] == 0 and payload["errors"]
