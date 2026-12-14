"""Library filesystem truth: ULIDs, sniffing, atomic meta/registry writes.

Layout (authoritative; Postgres is only a projection of this):
  library/items/<sha256[0:2]>/<ULID>/original.<ext>   (+ derivatives later)
  library/items/<sha256[0:2]>/<ULID>/meta.json
  library/items/<sha256[0:2]>/<ULID>/ai/               (AI sidecars, ADR 0006)
  library/library.json                                 (versioned registry)
  library/staging/                                     (crash-safe scratch)
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import struct
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

REGISTRY_VERSION = 1
META_VERSION = 1

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


def is_ulid(value: str) -> bool:
    """True when value is a syntactically valid ULID."""
    return bool(_ULID_RE.match(value))


def new_ulid(now_ms: int | None = None) -> str:
    """New ULID: 48-bit millisecond timestamp + 80 bits of randomness."""
    ts = int(time.time() * 1000) if now_ms is None else now_ms
    ts_part = "".join(_CROCKFORD[(ts >> shift) & 31] for shift in range(45, -1, -5))
    rand = secrets.randbits(80)
    rand_part = "".join(_CROCKFORD[(rand >> shift) & 31] for shift in range(75, -1, -5))
    return ts_part + rand_part


@dataclass(frozen=True)
class SniffedType:
    """Result of magic-byte sniffing: canonical ext, mime, kind, previewable."""

    ext: str
    mime: str
    kind: str  # image|video|pdf|download|unknown
    previewable: bool
    width: int | None = None
    height: int | None = None


def _jpeg_dims(data: bytes) -> tuple[int | None, int | None]:
    """Scan JPEG segments for a start-of-frame marker with dimensions."""
    i = 2
    sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in sof:
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 4 > len(data):
            break
        seglen = struct.unpack(">H", data[i + 2 : i + 4])[0]
        i += 2 + seglen
    return None, None


def sniff(header: bytes, filename: str = "") -> SniffedType:
    """Decide type from magic bytes (filename advisory). Unknown -> download-only."""
    if header.startswith(b"\xff\xd8\xff"):
        w, h = _jpeg_dims(header)
        return SniffedType("jpg", "image/jpeg", "image", True, w, h)
    if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24:
        w, h = struct.unpack(">II", header[16:24])
        return SniffedType("png", "image/png", "image", True, w, h)
    if header.startswith((b"GIF87a", b"GIF89a")) and len(header) >= 10:
        w, h = struct.unpack("<HH", header[6:10])
        return SniffedType("gif", "image/gif", "image", True, w, h)
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        w = h = None
        if header[12:16] == b"VP8X" and len(header) >= 30:
            w = 1 + int.from_bytes(header[24:27], "little")
            h = 1 + int.from_bytes(header[27:30], "little")
        return SniffedType("webp", "image/webp", "image", True, w, h)
    if header[:4] == b"RIFF" and header[8:12] == b"AVI ":
        return SniffedType("avi", "video/x-msvideo", "video", True)
    if header.startswith(b"%PDF-"):
        return SniffedType("pdf", "application/pdf", "pdf", True)
    if header.startswith(b"\xff\x0a"):  # JPEG XL codestream signature
        return SniffedType("jxl", "image/jpegxl", "image", True)
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in {b"avif", b"avis"}:
            return SniffedType("avif", "image/avif", "image", True)
        if brand in {b"heic", b"heix", b"mif1", b"mif2", b"msf1"}:
            return SniffedType("heic", "image/heic", "image", True)
        if brand in {b"jxl ", b"jxlc", b"jxls"}:
            return SniffedType("jxl", "image/jpegxl", "image", True)
        if brand == b"qt  ":
            return SniffedType("mov", "video/quicktime", "video", True)
        return SniffedType("mp4", "video/mp4", "video", True)
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        return SniffedType("webm", "video/webm", "video", True)
    text = header.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
    if text.startswith("<") and "<svg" in header.decode("utf-8", errors="ignore")[:4096]:
        return SniffedType("svg", "image/svg+xml", "image", True)
    suffix = Path(filename).suffix.lower().lstrip(".")
    download_exts = {
        "psd": "image/vnd.adobe.photoshop",
        "zip": "application/zip",
        "mp3": "audio/mpeg",
        "wav": "audio/wav",
        "flac": "audio/flac",
        "ogg": "audio/ogg",
        "ttf": "font/ttf",
        "otf": "font/otf",
        "woff": "font/woff",
        "woff2": "font/woff2",
    }
    raw_exts = {"cr2", "nef", "arw", "dng", "raf", "orf", "rw2"}
    if suffix in download_exts:
        return SniffedType(suffix, download_exts[suffix], "download", False)
    if suffix in raw_exts:
        return SniffedType(suffix, "image/x-raw", "download", False)
    ext = suffix if re.fullmatch(r"[a-z0-9]{1,16}", suffix) else "bin"
    return SniffedType(ext, "application/octet-stream", "unknown", False)


def stream_copy_hash(src: Path, dst: Path) -> tuple[str, int]:
    """Copy src to dst streaming, returning (sha256 hex, byte count). fsyncs dst."""
    hasher = hashlib.sha256()
    total = 0
    with src.open("rb") as fin, dst.open("wb") as fout:
        while chunk := fin.read(1024 * 1024):
            hasher.update(chunk)
            fout.write(chunk)
            total += len(chunk)
        fout.flush()
        os.fsync(fout.fileno())
    return hasher.hexdigest(), total


def hash_file(path: Path) -> tuple[str, int]:
    """SHA-256 of an existing file without modifying it."""
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            hasher.update(chunk)
            total += len(chunk)
    return hasher.hexdigest(), total


def read_header(path: Path, limit: int = 64 * 1024) -> bytes:
    """First bytes of a file for sniffing."""
    with path.open("rb") as fh:
        return fh.read(limit)


def atomic_write_json(path: Path, payload: dict) -> None:
    """tmp+fsync+rename write: readers see old or new, never partial."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def ensure_library_dirs(library: Path) -> None:
    """Ensure library init dirs exist, incl. `.tmp` spool on the library volume (#33).

    Starlette's multipart spool honors TMPDIR; compose points TMPDIR at
    `<library>/.tmp` so a >256MB upload spools to the library filesystem
    instead of dying ENOSPC on the 256m /tmp tmpfs.
    """
    library = Path(library)
    for name in ("items", "staging", ".tmp"):
        (library / name).mkdir(parents=True, exist_ok=True)


def empty_registry() -> dict:
    """Fresh versioned registry: folders, tags, SmartFolders, Boards."""
    return {
        "schema_version": REGISTRY_VERSION,
        "folders": [],
        "tags": [],
        "tag_groups": [],
        "smart_folders": [],
        "boards": [],
    }


def load_registry(library: Path) -> dict:
    """Load library.json (sections filled), or a fresh empty registry when absent."""
    path = library / "library.json"
    if not path.is_file():
        return empty_registry()
    data: dict = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("schema_version", REGISTRY_VERSION)
    for key in ("folders", "tags", "tag_groups", "smart_folders", "boards"):
        data.setdefault(key, [])
    return data


def serialize_registry(
    *,
    folders: Sequence[Mapping] = (),
    tags: Sequence[Mapping] = (),
    tag_groups: Sequence[Mapping] = (),
    smart_folders: Sequence[Mapping] = (),
    boards: Sequence[Mapping] = (),
) -> dict:
    """Canonical registry dict from row mappings (the one registry serializer).

    Used by rebuild/repair paths that regenerate `library.json` from the
    projection; live writers mutate a loaded registry entry-by-entry and
    persist via `save_registry`. TagAliases are always sorted; datetimes
    become ISO strings.
    """

    def _iso(value: object) -> object:
        """ISO-8601 for datetimes, passthrough otherwise."""
        return value.isoformat() if isinstance(value, datetime) else value

    def _float(value: object) -> float | None:
        """Float for spot geometry/crop values, None passthrough."""
        return None if value is None else float(value)  # type: ignore[arg-type]

    def _spot(spot: Mapping) -> dict:
        """One Spot registry entry mirroring the `spots` table columns."""
        return {
            "id": str(spot["id"]),
            "board_id": str(spot["board_id"]) if spot.get("board_id") else None,
            "item_id": str(spot["item_id"]) if spot.get("item_id") else None,
            "type": str(spot["type"]),
            "x": _float(spot.get("x")),
            "y": _float(spot.get("y")),
            "w": _float(spot.get("w")),
            "h": _float(spot.get("h")),
            "z": int(spot.get("z") or 0),
            "crop_x": _float(spot.get("crop_x")),
            "crop_y": _float(spot.get("crop_y")),
            "crop_w": _float(spot.get("crop_w")),
            "crop_h": _float(spot.get("crop_h")),
            "text": spot.get("text"),
            "remembered": bool(spot.get("remembered", False)),
            "created_at": _iso(spot.get("created_at")),
            "updated_at": _iso(spot.get("updated_at")),
        }

    return {
        "schema_version": REGISTRY_VERSION,
        "folders": [
            {
                "id": str(f["id"]),
                "parent_id": str(f["parent_id"]) if f.get("parent_id") else None,
                "name": str(f["name"]),
                "path": str(f["path"]),
            }
            for f in folders
        ],
        "tags": [
            {
                "id": str(t["id"]),
                "name": str(t["name"]),
                "aliases": sorted(str(a) for a in t.get("aliases", [])),
            }
            for t in tags
        ],
        "tag_groups": [
            {
                "id": str(g["id"]),
                "name": str(g["name"]),
                "tags": sorted(str(n) for n in g.get("tags", [])),
            }
            for g in tag_groups
        ],
        "smart_folders": [
            {
                "id": str(s["id"]),
                "name": str(s["name"]),
                "query": s["query"],
                "cached_count": s.get("cached_count"),
                "count_refreshed_at": _iso(s.get("count_refreshed_at")),
                "created_at": _iso(s.get("created_at")),
                "updated_at": _iso(s.get("updated_at")),
            }
            for s in smart_folders
        ],
        "boards": [
            {
                "id": str(b["id"]),
                "name": str(b["name"]),
                "created_at": _iso(b.get("created_at")),
                "updated_at": _iso(b.get("updated_at")),
                "spots": [_spot(s) for s in b.get("spots", [])],
            }
            for b in boards
        ],
    }


class LockReentryError(RuntimeError):
    """Same thread re-acquired a meta/registry lock it already holds."""


class LockTimeoutError(RuntimeError):
    """Bounded flock wait elapsed before the lock became available."""


_thread_state = threading.local()


def _held_locks() -> set[str]:
    """Per-thread set of held lockfile paths (re-entry guard state)."""
    held = getattr(_thread_state, "held", None)
    if held is None:
        held = set()
        _thread_state.held = held
    return held


@contextlib.contextmanager
def _flock(lock_path: Path, timeout: float) -> Iterator[None]:
    """Exclusive flock on `lock_path` with bounded wait; never unlinks the file."""
    key = str(lock_path.resolve())
    held = _held_locks()
    if key in held:
        raise LockReentryError(f"lock already held by this thread: {lock_path}")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(f"timed out waiting for lock: {lock_path}") from None
                time.sleep(0.01)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@contextlib.contextmanager
def item_lock(library: Path, ulid: str, *, timeout: float = 30.0) -> Iterator[None]:
    """Exclusive per-Item lock (`.locks/items/<ULID>.lock`, never unlinked)."""
    with _flock(Path(library) / ".locks" / "items" / f"{ulid}.lock", timeout):
        yield


@contextlib.contextmanager
def registry_lock(library: Path, *, timeout: float = 30.0) -> Iterator[None]:
    """Exclusive registry lock (`.locks/registry.lock`, never unlinked)."""
    with _flock(Path(library) / ".locks" / "registry.lock", timeout):
        yield


def mutate_registry(library: Path, mutator: Callable[[dict], object]) -> object:
    """Load-mutate-save the registry under the registry lock; returns mutator's result."""
    with registry_lock(Path(library)):
        registry = load_registry(Path(library))
        result = mutator(registry)
        save_registry(Path(library), registry)
        return result


def _resolve_db_seq(db_seq: int | Callable[[], int]) -> int:
    """Current DB meta_seq from an int or a reader callable (read inside the lock)."""
    return int(db_seq()) if callable(db_seq) else int(db_seq)


def _meta_seq_of(meta: Mapping) -> int:
    """meta_seq of a meta dict; missing/invalid reads 0 (legacy tolerated)."""
    try:
        return int(meta.get("meta_seq") or 0)
    except (TypeError, ValueError):
        return 0


def _disk_meta_seq(item_dir: Path) -> int:
    """On-disk meta_seq for an Item dir (0 when meta.json is absent/unreadable)."""
    try:
        meta = json.loads((Path(item_dir) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    return _meta_seq_of(meta) if isinstance(meta, dict) else 0


def _library_for_item_dir(item_dir: Path) -> Path | None:
    """Library root for a published item dir (`items/<shard>/<ULID>`), else None."""
    item_dir = Path(item_dir)
    if item_dir.parent.parent.name == "items":
        return item_dir.parents[2]
    return None


def write_item_meta_first(
    item_dir: Path,
    meta: dict,
    project_fn: Callable[[], None],
    *,
    library: Path | None = None,
    db_seq: int | Callable[[], int] = 0,
    bump_seq: bool = True,
) -> None:
    """Meta-first write protocol: `meta.json` (truth) lands, then project.

    `project_fn` runs only after the atomic meta write succeeds, so a
    crash leaves truth ahead of the projection (repairable by
    verify/rebuild), never the reverse. The projection is caller code
    (DB transaction, sidecars) — this helper owns only the ordering.

    The write runs under the per-Item flock (derived from the published
    item-dir shape, or `library` for staging dirs). With `bump_seq`
    (default) the item's `meta_seq` is set in place to
    max(disk, DB, caller-preset) + 1 before the write, so a `project_fn`
    closure capturing `meta` projects the new seq; missing seq reads 0
    (no META_VERSION bump). Repair paths that must land an exact seq
    (DB->meta rewrite) pass `bump_seq=False` with `meta_seq` preset.
    """
    root = Path(library) if library is not None else _library_for_item_dir(item_dir)
    lock_ctx: contextlib.AbstractContextManager[None] = (
        item_lock(root, Path(item_dir).name) if root is not None else contextlib.nullcontext()
    )
    with lock_ctx:
        if bump_seq:
            meta["meta_seq"] = (
                max(_disk_meta_seq(item_dir), _resolve_db_seq(db_seq), _meta_seq_of(meta)) + 1
            )
        atomic_write_json(Path(item_dir) / "meta.json", meta)
        project_fn()


def mutate_item_meta_first(
    item_dir: Path,
    mutate: Callable[[dict], object],
    project: Callable[[dict], None],
    *,
    library: Path,
    db_seq: int | Callable[[], int] = 0,
) -> dict:
    """Item-locked read-modify-write: fresh meta in, mutate closure, bump, write, project.

    The disk meta is re-read inside the item lock, then `mutate(meta)`
    runs (returning False aborts with no write/project), `meta_seq` is
    bumped to max(disk, DB) + 1, the meta lands atomically, and
    `project(meta)` runs. Returns the resulting meta dict.
    """
    item_dir = Path(item_dir)
    with item_lock(Path(library), item_dir.name):
        try:
            meta: dict = json.loads((item_dir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        disk_seq = _meta_seq_of(meta)
        if mutate(meta) is False:
            return meta
        meta["meta_seq"] = max(disk_seq, _resolve_db_seq(db_seq)) + 1
        atomic_write_json(item_dir / "meta.json", meta)
        project(meta)
        return meta


def save_registry(library: Path, registry: dict) -> None:
    """Atomically persist the registry."""
    atomic_write_json(library / "library.json", registry)


def item_dir_for(library: Path, sha256: str, ulid: str) -> Path:
    """Shard path for an Item: items/<sha[0:2]>/<ULID>/."""
    return library / "items" / sha256[:2] / ulid


def list_item_dirs(library: Path) -> list[Path]:
    """All published Item dirs under items/<shard>/<ULID>/."""
    root = library / "items"
    if not root.is_dir():
        return []
    return sorted(
        p for shard in root.iterdir() if shard.is_dir() for p in shard.iterdir() if p.is_dir()
    )
