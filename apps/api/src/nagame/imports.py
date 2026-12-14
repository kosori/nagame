"""Secondary ingress service (#10): web upload, SSRF-guarded URL, capped zip.

Every path lands through the one ingest pipeline (`execute_import`): bytes
are streamed to library staging (hashed + size-capped while copying), then
the staged file/tree is submitted exactly like an inbox import — same
sniff/ULID/meta-first publish, same duplicate-provenance merge. The only
ingress-specific stamp is SourceProvenance (`source` = web_upload |
url_import | zip_import, plus origin_url for URL fetches).

Disk guardrails: projected bytes are checked against LIBRARY_PATH free
space before anything lands; at >=85% used (or when the projection would
cross 85%) the import is refused gracefully before any metadata write.
75% is warn-level and reported back to the caller.
"""

import hashlib
import http.client
import ipaddress
import os
import shutil
import socket
import ssl
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Protocol
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from sqlalchemy import Engine

from nagame.ingest import ImportResult, execute_import
from nagame.store import new_ulid

UPLOAD_MAX_BYTES = 1024**3  # 1 GiB per file (spec cap)
URL_MAX_BYTES = 200 * 1024**2  # 200 MiB
ZIP_MAX_ENTRIES = 10_000
ZIP_MAX_UNCOMPRESSED_BYTES = 1024**3  # 1 GiB uncompressed total
ZIP_MAX_RATIO = 100  # per-entry uncompressed:compressed ceiling
DISK_WARN_PERCENT = 75.0
DISK_CRITICAL_PERCENT = 85.0

_CHUNK = 1024 * 1024


class ImportsError(Exception):
    """Base for ingress refusals (API layer maps these to generic details)."""


class UploadTooLargeError(ImportsError):
    """Streamed bytes crossed the ingress size cap; staging was cleaned."""


class DiskCriticalError(ImportsError):
    """Library disk is at/over the critical threshold; import refused."""


class DiskInsufficientError(ImportsError):
    """Projected bytes do not fit in the library filesystem's free space."""


class UrlImportError(ImportsError):
    """Any URL fetch/SSRF failure. Message is always the same generic text."""


class UrlTooLargeError(UrlImportError):
    """Fetched body crossed the URL size cap (still generic at the API)."""


class ZipImportError(ImportsError):
    """Whole-archive zip refusal (not a zip, or entry-count quota)."""


@dataclass(frozen=True)
class DiskStatus:
    """Free-space snapshot of the library filesystem."""

    total_bytes: int
    used_bytes: int
    free_bytes: int
    used_percent: float
    level: str  # ok | warn | critical


@dataclass
class ImportOutcome:
    """Ingest result plus the disk level observed before landing."""

    result: ImportResult
    disk_level: str = "ok"
    size_bytes: int = 0

    def to_dict(self) -> dict:
        """JSON-ready import summary (ingest result + disk level)."""
        return {**self.result.to_dict(), "disk_level": self.disk_level}


def disk_status(library_path: Path, *, usage: tuple[int, int, int] | None = None) -> DiskStatus:
    """Free-space status for the library filesystem (walk up to an existing dir)."""
    if usage is None:
        probe = Path(library_path)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        usage = shutil.disk_usage(probe)
    total, used, free = usage
    percent = (used / total * 100) if total else 100.0
    if percent >= DISK_CRITICAL_PERCENT:
        level = "critical"
    elif percent >= DISK_WARN_PERCENT:
        level = "warn"
    else:
        level = "ok"
    return DiskStatus(
        total_bytes=int(total),
        used_bytes=int(used),
        free_bytes=int(free),
        used_percent=round(percent, 2),
        level=level,
    )


def ensure_disk_capacity(
    library_path: Path,
    projected_bytes: int = 0,
    *,
    usage: tuple[int, int, int] | None = None,
) -> DiskStatus:
    """Refuse (raise) when at critical usage or the projection does not fit.

    A projection that would push usage to >=85% is also refused, so a write
    never silently crosses into critical. Warn (<85%) passes and is reported.
    """
    status = disk_status(library_path, usage=usage)
    if status.level == "critical":
        raise DiskCriticalError("library disk is critical; import refused")
    if projected_bytes > status.free_bytes:
        raise DiskInsufficientError("projected import exceeds library free space")
    if status.total_bytes and projected_bytes > 0:
        projected_percent = (status.used_bytes + projected_bytes) / status.total_bytes * 100
        if projected_percent >= DISK_CRITICAL_PERCENT:
            raise DiskCriticalError("projected import would reach the disk critical threshold")
    return status


def ensure_fits_in_free(
    library_path: Path,
    already_on_disk_bytes: int = 0,
    *,
    usage: tuple[int, int, int] | None = None,
) -> DiskStatus:
    """Fit-only check for bytes already staged on the library filesystem (#33).

    Refuses only when actual usage is at/over critical (>=85%). The
    already-on-disk bytes are already counted in the used/free snapshot, so
    they are never projected again — adding them would double-count the
    caller's own staging and refuse fits that actually land.
    """
    if already_on_disk_bytes < 0:
        raise ValueError("already_on_disk_bytes must be >= 0")
    status = disk_status(library_path, usage=usage)
    if status.level == "critical":
        raise DiskCriticalError("library disk is critical; import refused")
    return status


def sanitize_folder(folder: str | None) -> str | None:
    """Validate a drop-context Folder path: relative, no traversal, no empties."""
    if folder is None:
        return None
    cleaned = folder.strip().strip("/")
    if not cleaned:
        return None
    parts = PurePosixPath(cleaned).parts
    if any(part in {"", ".", ".."} for part in parts) or "\\" in cleaned or "\x00" in cleaned:
        raise ValueError("invalid folder path")
    return "/".join(parts)


def sanitize_filename(filename: str) -> str:
    """Basename-only submitted filename; leading dots neutralised for staging."""
    name = Path(filename.replace("\\", "/")).name.strip()
    if not name or name in {".", ".."}:
        return "upload"
    if name.startswith("."):
        name = "_" + name
    return name


@dataclass(frozen=True)
class StagedFile:
    """A streamed-to-staging payload: path, size, sha256, submitted filename."""

    path: Path
    size_bytes: int
    sha256: str
    filename: str


def stream_to_staging(
    chunks: Iterable[bytes],
    staging_dir: Path,
    filename: str,
    *,
    max_bytes: int,
) -> StagedFile:
    """Stream `chunks` to a fresh staging file, hashing + capping while copying.

    On cap breach or any reader error the partial file and its staging
    directory are removed before the exception propagates.
    """
    staging_dir = Path(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=staging_dir, prefix="incoming-"))
    name = sanitize_filename(filename)
    dest = work / name
    hasher = hashlib.sha256()
    total = 0
    try:
        with dest.open("wb") as out:
            for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise UploadTooLargeError("upload exceeds the size cap")
                hasher.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return StagedFile(path=dest, size_bytes=total, sha256=hasher.hexdigest(), filename=name)


def import_upload(
    chunks: Iterable[bytes],
    filename: str,
    library: Path,
    engine: Engine,
    *,
    max_bytes: int = UPLOAD_MAX_BYTES,
    batch_id: str | None = None,
    folder: str | None = None,
    disk_usage: tuple[int, int, int] | None = None,
    declared_bytes: int | None = None,
) -> ImportOutcome:
    """Web upload: stream to staging (capped), then land via execute_import.

    Provenance records `source=web_upload` with the submitted filename as
    origin_path. Duplicate bytes append provenance + union Folder instead
    of a second Item (ingest pipeline semantics). When the caller knows a
    declared length (Content-Length), capacity is preflighted against it
    before any staging write; after staging the fit-only check decides —
    the staged bytes are already on disk and must not be double-counted.
    """
    library = Path(library)
    folder_path = sanitize_folder(folder)
    status = ensure_disk_capacity(library, declared_bytes or 0, usage=disk_usage)
    staging_root = library / "staging"
    staged = stream_to_staging(chunks, staging_root, filename, max_bytes=max_bytes)
    work_dir = staged.path.parent.parent
    try:
        status = ensure_fits_in_free(library, staged.size_bytes, usage=disk_usage)
        result = execute_import(
            staged.path,
            library=library,
            engine=engine,
            batch_id=batch_id,
            source_kind="web_upload",
            folder_path=folder_path,
            disk_usage=disk_usage,
            provenance_by_path={
                staged.filename: {"origin_path_override": staged.filename},
            },
        )
        return ImportOutcome(result=result, disk_level=status.level, size_bytes=staged.size_bytes)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


@dataclass(frozen=True)
class UrlLimits:
    """URL fetch caps + timeouts (spec: 200MB, 5s connect / 30s read, 3 redirects)."""

    max_bytes: int = URL_MAX_BYTES
    max_redirects: int = 3
    connect_timeout: float = 5.0
    read_timeout: float = 30.0


@dataclass(frozen=True)
class ZipLimits:
    """Zip quotas (spec: 10k entries, 1GB uncompressed, 100:1 ratio, depth 1)."""

    max_entries: int = ZIP_MAX_ENTRIES
    max_uncompressed_bytes: int = ZIP_MAX_UNCOMPRESSED_BYTES
    max_ratio: float = float(ZIP_MAX_RATIO)


@dataclass
class ZipExtraction:
    """Extraction outcome: relpaths written to the staging tree + per-entry errors."""

    extracted: list[str] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    total_uncompressed_bytes: int = 0


@dataclass(frozen=True)
class FetchedUrl:
    """A fetched URL body staged to disk, with its final (post-redirect) URL."""

    path: Path
    size_bytes: int
    sha256: str
    final_url: str
    content_type: str | None
    filename: str


Resolver = Callable[[str, int], Iterable[str]]

_URL_GENERIC = "url import failed"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class TransportResponse(Protocol):
    """One HTTP response at the network edge (real or test double)."""

    @property
    def status(self) -> int:
        """HTTP status code."""
        ...

    @property
    def headers(self) -> Mapping[str, str]:
        """Response headers (keys may be any case; fetcher normalises)."""
        ...

    @property
    def body(self) -> Iterable[bytes]:
        """Response body blocks."""
        ...

    def close(self) -> None:
        """Release the connection; called always, exactly once by the fetcher."""
        ...


Transport = Callable[[str, list[str], float, float], TransportResponse]


def _default_resolver(host: str, port: int) -> list[str]:
    """Resolve via getaddrinfo, returning deduplicated IP strings."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        ip = str(sockaddr[0])
        if ip not in ips:
            ips.append(ip)
    return ips


def _validate_url(url: str, resolver: Resolver) -> tuple[str, list[str]]:
    """SSRF-validate one hop; return (fragmentless URL, validated IPs).

    Rejects (all with the same generic error): non-http(s) schemes, any
    credentials, missing host, any port but 80/http or 443/https, DNS
    failures, and ANY resolved address that is not a global unicast IP
    (private / loopback / link-local / reserved / multicast / unspecified).
    """
    if not url or len(url) > 8192:
        raise UrlImportError(_URL_GENERIC)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise UrlImportError(_URL_GENERIC) from None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise UrlImportError(_URL_GENERIC)
    if parsed.username or parsed.password:
        raise UrlImportError(_URL_GENERIC)
    allowed_port = 80 if scheme == "http" else 443
    if port is not None and port != allowed_port:
        raise UrlImportError(_URL_GENERIC)
    host = parsed.hostname.rstrip(".").lower()
    if not host:
        raise UrlImportError(_URL_GENERIC)
    try:
        resolved = list(resolver(host, port or allowed_port))
    except Exception:
        raise UrlImportError(_URL_GENERIC) from None
    ips: list[str] = []
    for raw in resolved:
        try:
            ip = ipaddress.ip_address(str(raw))
        except ValueError:
            raise UrlImportError(_URL_GENERIC) from None
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
            or not ip.is_global
        ):
            raise UrlImportError(_URL_GENERIC)
        if str(ip) not in ips:
            ips.append(str(ip))
    if not ips:
        raise UrlImportError(_URL_GENERIC)
    netloc_host = f"[{host}]" if ":" in host else host
    netloc = netloc_host + (f":{port}" if port is not None else "")
    clean = urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))
    return clean, ips


@dataclass
class _PinnedResponse:
    """http.client response bound to a pre-connected, IP-pinned socket."""

    status: int
    headers: dict[str, str]
    body: Iterable[bytes]
    _conn: http.client.HTTPConnection

    def close(self) -> None:
        """Close the underlying connection (idempotent)."""
        self._conn.close()


def _pinned_transport(
    url: str, ips: list[str], connect_timeout: float, read_timeout: float
) -> _PinnedResponse:
    """Connect to the already-validated IP (no second DNS lookup), SNI = host.

    Pinning the validated address closes the DNS-rebinding window between
    validation and connect for the real transport.
    """
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    sock = socket.create_connection((ips[0], port), timeout=connect_timeout)
    if parsed.scheme == "https":
        context = ssl.create_default_context()
        sock = context.wrap_socket(sock, server_hostname=host)
    sock.settimeout(read_timeout)
    conn = http.client.HTTPConnection(host, port, timeout=read_timeout)
    conn.sock = sock
    port_suffix = f":{port}" if parsed.port is not None else ""
    conn.request(
        "GET",
        target,
        headers={
            "Host": host + port_suffix,
            "User-Agent": "nagame-url-import/1",
            "Accept": "*/*",
            "Connection": "close",
        },
    )
    raw = conn.getresponse()

    def chunks() -> Iterable[bytes]:
        """Yield the response body in blocks until EOF."""
        while True:
            block = raw.read(64 * 1024)
            if not block:
                return
            yield block

    return _PinnedResponse(
        status=raw.status,
        headers={k.lower(): v for k, v in raw.getheaders()},
        body=chunks(),
        _conn=conn,
    )


_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


class _EntryRejected(Exception):
    """Internal: per-entry refusal carrying the public reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _safe_zip_relpath(name: str) -> PurePosixPath | None:
    """Member relpath, or None for traversal/absolute/drive/backslash shapes."""
    if not name or "\\" in name or "\x00" in name:
        return None
    if name.startswith("/") or (len(name) > 1 and name[1] == ":" and name[0].isalpha()):
        return None
    parts = [p for p in name.split("/") if p not in {"", "."}]
    if not parts or any(p == ".." for p in parts):
        return None
    return PurePosixPath(*parts)


def _is_symlink_entry(info: zipfile.ZipInfo) -> bool:
    """True for Unix symlink members (mode in the high external-attr words)."""
    if info.create_system != 3:
        return False
    return stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF)


def _is_other_special_entry(info: zipfile.ZipInfo) -> bool:
    """True for non-regular, non-dir Unix members (fifo/device/socket)."""
    if info.create_system != 3:
        return False
    mode = (info.external_attr >> 16) & 0xFFFF
    type_bits = stat.S_IFMT(mode)
    return bool(type_bits) and type_bits not in {stat.S_IFREG, stat.S_IFDIR}


def extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    limits: ZipLimits | None = None,
) -> ZipExtraction:
    """Streaming quota extraction into dest_dir; per-entry failure isolation.

    Whole-archive refusals (not a zip, entry-count quota) raise
    ZipImportError before anything is written. Per-entry refusals (traversal,
    symlink/special, nested zip by name or magic, >ratio, cumulative quota,
    CRC/unreadable) delete the partial member and are recorded in
    `errors`; successfully extracted members survive for the pipeline, so a
    partial extraction never leaves an orphan Item behind.
    """
    limits = limits or ZipLimits()
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        archive = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile, EOFError):
        raise ZipImportError("not a readable zip archive") from None
    extraction = ZipExtraction()
    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_entries:
            raise ZipImportError("zip entry count exceeds the quota")
        for info in infos:
            name = info.filename
            rel = _safe_zip_relpath(name)
            if rel is None:
                extraction.errors.append({"path": name, "reason": "traversal_rejected"})
                continue
            if _is_symlink_entry(info):
                extraction.errors.append({"path": name, "reason": "symlink_rejected"})
                continue
            if _is_other_special_entry(info):
                extraction.errors.append({"path": name, "reason": "unsupported_entry"})
                continue
            dest = dest_dir.joinpath(*rel.parts)
            if info.is_dir() or name.endswith("/"):
                dest.mkdir(parents=True, exist_ok=True)
                continue
            if name.lower().endswith(".zip"):
                extraction.errors.append({"path": name, "reason": "nested_zip_rejected"})
                continue
            if info.compress_size == 0 and info.file_size > 0:
                extraction.errors.append({"path": name, "reason": "ratio_exceeded"})
                continue
            if info.compress_size > 0 and info.file_size / info.compress_size > limits.max_ratio:
                extraction.errors.append({"path": name, "reason": "ratio_exceeded"})
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            try:
                with archive.open(info, "r") as src, dest.open("wb") as out:
                    first = True
                    while chunk := src.read(64 * 1024):
                        if first and chunk[:4] in _ZIP_MAGICS:
                            raise _EntryRejected("nested_zip_rejected")
                        first = False
                        written += len(chunk)
                        if extraction.total_uncompressed_bytes + written > (
                            limits.max_uncompressed_bytes
                        ):
                            raise _EntryRejected("quota_exceeded")
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                if info.compress_size == 0 and written > 0:
                    raise _EntryRejected("ratio_exceeded")
                if info.compress_size > 0 and written / info.compress_size > limits.max_ratio:
                    raise _EntryRejected("ratio_exceeded")
            except _EntryRejected as rejected:
                dest.unlink(missing_ok=True)
                extraction.errors.append({"path": name, "reason": rejected.reason})
                continue
            except (
                zipfile.BadZipFile,
                RuntimeError,
                NotImplementedError,
                EOFError,
                OSError,
                zlib.error,
            ):
                dest.unlink(missing_ok=True)
                extraction.errors.append({"path": name, "reason": "unreadable_entry"})
                continue
            extraction.total_uncompressed_bytes += written
            extraction.extracted.append(rel.as_posix())
    return extraction


def zip_declared_uncompressed_bytes(zip_path: Path) -> int:
    """Sum of ZipInfo.file_size over the archive (#33 pre-extract projection).

    Reads only the central directory. A declared-size lie (small declared,
    big actual) cannot bypass the bound: extraction enforces its own
    streaming quota per chunk before any member lands.
    """
    try:
        with zipfile.ZipFile(zip_path) as archive:
            return sum(info.file_size for info in archive.infolist())
    except (OSError, zipfile.BadZipFile, EOFError):
        raise ZipImportError("not a readable zip archive") from None


def import_zip(
    zip_path: Path,
    library: Path,
    engine: Engine,
    *,
    limits: ZipLimits | None = None,
    batch_id: str | None = None,
    folder: str | None = None,
    disk_usage: tuple[int, int, int] | None = None,
    max_compressed_bytes: int | None = None,
    zip_name: str | None = None,
) -> ImportOutcome:
    """Zip import: quota-extract to staging, then land via execute_import.

    Member provenance is `zip_import` with origin `<archive>!<member>`.
    Whole-archive quota/shape refusals raise ZipImportError before any
    write; per-entry failures are reported in result.errors alongside the
    members that did land.
    """
    library = Path(library)
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise ZipImportError("zip archive not found")
    if max_compressed_bytes is not None and zip_path.stat().st_size > max_compressed_bytes:
        raise UploadTooLargeError("zip archive exceeds the size cap")
    folder_path = sanitize_folder(folder)
    status = ensure_disk_capacity(library, 0, usage=disk_usage)
    # Declared-size precheck BEFORE any extraction write (#33); the
    # streaming quota inside extract_zip remains the bound against lies.
    declared = zip_declared_uncompressed_bytes(zip_path)
    # Honest accounting (#33 follow-up): a zip staged INSIDE the library
    # (HTTP path) is already counted in the usage snapshot and is removed
    # after landing, so project only the net-new bytes beyond the staged
    # copy. An external zip (CLI) is not in the snapshot — project fully.
    staged_inside = zip_path.resolve().is_relative_to(library.resolve())
    projected_new = max(0, declared - zip_path.stat().st_size) if staged_inside else declared
    status = ensure_disk_capacity(library, projected_new, usage=disk_usage)
    (library / "staging").mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=library / "staging", prefix="zip-"))
    try:
        tree = work / "tree"
        extract_dir = tree.joinpath(*folder_path.split("/")) if folder_path else tree
        extraction = extract_zip(zip_path, extract_dir, limits=limits)
        status = ensure_fits_in_free(library, extraction.total_uncompressed_bytes, usage=disk_usage)
        batch = batch_id or new_ulid()
        if extraction.extracted:
            archive_name = zip_name or zip_path.name
            prefix = f"{folder_path}/" if folder_path else ""
            result = execute_import(
                tree,
                library=library,
                engine=engine,
                batch_id=batch,
                disk_usage=disk_usage,
                source_kind="zip_import",
                provenance_by_path={
                    f"{prefix}{rel}": {"origin_path_override": f"{archive_name}!{rel}"}
                    for rel in extraction.extracted
                },
            )
        else:
            result = ImportResult(batch_id=batch)
        result.errors = [*extraction.errors, *result.errors]
        return ImportOutcome(
            result=result,
            disk_level=status.level,
            size_bytes=extraction.total_uncompressed_bytes,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


def fetch_url_to_staging(
    url: str,
    staging_dir: Path,
    *,
    limits: UrlLimits | None = None,
    resolver: Resolver | None = None,
    transport: Transport | None = None,
    on_declared_length: Callable[[int], object] | None = None,
) -> FetchedUrl:
    """SSRF-guarded fetch streamed to staging under the size cap.

    Every hop (initial + each redirect, max 3) is re-validated. All failure
    modes raise UrlImportError with one generic message; the staged partial
    is always removed. Content type comes from magic bytes downstream (the
    ingest sniff); the header is carried through for the record only.
    `on_declared_length`, when given, runs with the remote Content-Length
    before any staging write (#33 disk preflight); its exceptions propagate
    unchanged (never collapsed into the generic URL error).
    """
    limits = limits or UrlLimits()
    resolve = resolver or _default_resolver
    fetch = transport or _pinned_transport
    staging_dir = Path(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    current = url
    for hop in range(limits.max_redirects + 1):
        clean, ips = _validate_url(current, resolve)
        try:
            response = fetch(clean, ips, limits.connect_timeout, limits.read_timeout)
        except UrlImportError:
            raise
        except Exception:
            raise UrlImportError(_URL_GENERIC) from None
        try:
            headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            if response.status in _REDIRECT_STATUSES:
                location = headers.get("location")
                if not location or hop == limits.max_redirects:
                    raise UrlImportError(_URL_GENERIC)
                current = urljoin(clean, location)
                continue
            if response.status != 200:
                raise UrlImportError(_URL_GENERIC)
            declared = headers.get("content-length")
            if declared is not None:
                try:
                    declared_int = int(declared)
                except ValueError:
                    raise UrlImportError(_URL_GENERIC) from None
                if declared_int > limits.max_bytes:
                    raise UrlTooLargeError(_URL_GENERIC)
                if on_declared_length is not None:
                    on_declared_length(declared_int)
            parsed = urlsplit(clean)
            base = unquote(Path(parsed.path).name) if parsed.path else ""
            filename = sanitize_filename(base) if base else "download"
            work = Path(tempfile.mkdtemp(dir=staging_dir, prefix="incoming-"))
            dest = work / filename
            hasher = hashlib.sha256()
            total = 0
            try:
                with dest.open("wb") as out:
                    for chunk in response.body:
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > limits.max_bytes:
                            raise UrlTooLargeError(_URL_GENERIC)
                        hasher.update(chunk)
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
            except UrlImportError:
                shutil.rmtree(work, ignore_errors=True)
                raise
            except Exception:
                shutil.rmtree(work, ignore_errors=True)
                raise UrlImportError(_URL_GENERIC) from None
            if total == 0:
                shutil.rmtree(work, ignore_errors=True)
                raise UrlImportError(_URL_GENERIC)
            return FetchedUrl(
                path=dest,
                size_bytes=total,
                sha256=hasher.hexdigest(),
                final_url=clean,
                content_type=headers.get("content-type"),
                filename=filename,
            )
        finally:
            response.close()
    raise UrlImportError(_URL_GENERIC)


def import_from_url(
    url: str,
    library: Path,
    engine: Engine,
    *,
    limits: UrlLimits | None = None,
    resolver: Resolver | None = None,
    transport: Transport | None = None,
    batch_id: str | None = None,
    folder: str | None = None,
    disk_usage: tuple[int, int, int] | None = None,
) -> ImportOutcome:
    """URL import: guarded fetch to staging, then the shared ingest pipeline.

    The final (post-redirect) URL is stamped on SourceProvenance
    (`source=url_import`, origin_url) and on the Item display `source_url`;
    on duplicates it fills an empty source_url only (pipeline semantics).
    """
    library = Path(library)
    folder_path = sanitize_folder(folder)
    status = ensure_disk_capacity(library, 0, usage=disk_usage)
    fetched = fetch_url_to_staging(
        url,
        library / "staging",
        limits=limits,
        resolver=resolver,
        transport=transport,
        on_declared_length=lambda n: ensure_disk_capacity(library, n, usage=disk_usage),
    )
    work_dir = fetched.path.parent.parent
    try:
        status = ensure_fits_in_free(library, fetched.size_bytes, usage=disk_usage)
        result = execute_import(
            fetched.path,
            library=library,
            engine=engine,
            batch_id=batch_id,
            disk_usage=disk_usage,
            source_kind="url_import",
            origin_url=fetched.final_url,
            source_url=fetched.final_url,
            folder_path=folder_path,
            provenance_by_path={
                fetched.filename: {"origin_path_override": fetched.final_url},
            },
        )
        return ImportOutcome(result=result, disk_level=status.level, size_bytes=fetched.size_bytes)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
