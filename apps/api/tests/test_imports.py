"""Imports seam (#10): upload streaming, URL SSRF guard, zip quotas, disk guardrails.

Service layer against real Postgres + temp library (conftest), plus the URL
network edge faked at the transport seam (resolver + transport) so redirect /
DNS-rebinding shapes are exercisable without a public server. The SSRF
validator itself is also exercised with the real resolver for literal hosts.
"""

import hashlib
import json
import struct
import zipfile
from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select, text

from nagame import imports
from nagame.imports import (
    DiskCriticalError,
    DiskInsufficientError,
    UploadTooLargeError,
    UrlImportError,
    ZipImportError,
    ZipLimits,
    disk_status,
    ensure_disk_capacity,
    import_from_url,
    import_upload,
    import_zip,
    stream_to_staging,
)
from nagame.store import list_item_dirs
from nagame.tables import items


def png_bytes(width: int = 3, height: int = 5) -> bytes:
    """Minimal PNG: signature + IHDR chunk declaring width/height."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
        + b"\x00" * 16
    )


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection tables between service tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tag_group_members, jobs, events, items, folders, "
                "tags, tag_aliases, tag_groups, models RESTART IDENTITY CASCADE"
            )
        )


def item_count(engine: Engine) -> int:
    """Projection row count."""
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(items)).scalar() or 0


def only_item_meta(engine: Engine, library_path: Path) -> dict:
    """meta.json of the single ingested Item."""
    with engine.connect() as conn:
        row = conn.execute(select(items)).mappings().one()
    meta = json.loads(
        (library_path / "items" / row["sha256"][:2] / row["id"] / "meta.json").read_text()
    )
    return {**dict(row), **meta, "_meta": meta}


def staging_children(library_path: Path) -> list[Path]:
    """Leftovers under library/staging (must be empty after every import)."""
    root = library_path / "staging"
    return sorted(root.rglob("*")) if root.is_dir() else []


# --- disk guardrails -------------------------------------------------------


def test_disk_status_thresholds() -> None:
    """75% warns, 85% is critical; ok below 75."""
    assert disk_status(Path("/tmp"), usage=(1000, 749, 251)).level == "ok"
    assert disk_status(Path("/tmp"), usage=(1000, 750, 250)).level == "warn"
    assert disk_status(Path("/tmp"), usage=(1000, 849, 151)).level == "warn"
    assert disk_status(Path("/tmp"), usage=(1000, 850, 150)).level == "critical"
    status = disk_status(Path("/tmp"), usage=(1000, 800, 200))
    assert (status.total_bytes, status.used_bytes, status.free_bytes) == (1000, 800, 200)
    assert status.used_percent == 80.0


def test_disk_capacity_refuses_at_critical_and_when_projected_does_not_fit() -> None:
    """Critical usage refuses even zero-projected writes; oversized projections refuse."""
    with pytest.raises(DiskCriticalError):
        ensure_disk_capacity(Path("/tmp"), 0, usage=(1000, 900, 100))
    with pytest.raises(DiskInsufficientError):
        ensure_disk_capacity(Path("/tmp"), 201, usage=(1000, 100, 200))
    # Projected write crossing into critical is refused gracefully too.
    with pytest.raises(DiskCriticalError):
        ensure_disk_capacity(Path("/tmp"), 60, usage=(1000, 800, 200))
    ok = ensure_disk_capacity(Path("/tmp"), 40, usage=(1000, 800, 200))
    assert ok.level == "warn"


# --- streaming upload staging ----------------------------------------------


def test_stream_to_staging_hashes_and_counts(tmp_path: Path) -> None:
    """Staging copy hashes during the stream and reports size + sha."""
    chunks = [png_bytes()[:10], png_bytes()[10:]]
    staged = stream_to_staging(iter(chunks), tmp_path / "staging", "shot.png", max_bytes=10_000)
    assert staged.size_bytes == len(png_bytes())
    assert staged.sha256 == hashlib.sha256(png_bytes()).hexdigest()
    assert staged.path.read_bytes() == png_bytes()
    assert staged.filename == "shot.png"


def test_stream_to_staging_over_cap_aborts_and_cleans_up(tmp_path: Path) -> None:
    """Crossing the byte cap mid-stream removes the partial staged file."""
    chunks = [b"x" * 600, b"y" * 600]
    with pytest.raises(UploadTooLargeError):
        stream_to_staging(iter(chunks), tmp_path / "staging", "big.png", max_bytes=1000)
    leftovers = (
        [p for p in (tmp_path / "staging").rglob("*")] if (tmp_path / "staging").exists() else []
    )
    assert leftovers == []


def test_stream_to_staging_reader_failure_cleans_up(tmp_path: Path) -> None:
    """A reader that raises mid-stream leaves no staged partial behind."""

    def boom() -> Iterable[bytes]:
        yield b"partial"
        raise RuntimeError("client went away")

    with pytest.raises(RuntimeError, match="client went away"):
        stream_to_staging(boom(), tmp_path / "staging", "gone.png", max_bytes=10_000)
    leftovers = (
        [p for p in (tmp_path / "staging").rglob("*")] if (tmp_path / "staging").exists() else []
    )
    assert leftovers == []


# --- web upload through the shared pipeline ---------------------------------


def test_web_upload_lands_through_ingest_pipeline_with_provenance(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Upload = same staging/hash/ULID pipeline; provenance records web_upload."""
    body = png_bytes()
    outcome = import_upload(
        iter([body]), "holiday.png", library_path, migrated_engine, batch_id="up-1"
    )
    assert outcome.result.new_items == 1
    assert outcome.result.errors == []
    item = only_item_meta(migrated_engine, library_path)
    assert item["ext"] == "png"
    assert item["submitted_filename"] == "holiday.png"
    assert item["title"] == "holiday"
    provenance = item["provenance"]
    assert len(provenance) == 1
    assert provenance[0]["source"] == "web_upload"
    assert provenance[0]["origin_path"] == "holiday.png"
    assert provenance[0]["batch_id"] == "up-1"
    assert list_item_dirs(library_path)
    assert staging_children(library_path) == []


def test_web_upload_duplicate_appends_provenance_no_second_item(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Identical bytes uploaded twice: one Item, two SourceProvenance entries."""
    body = png_bytes()
    import_upload(iter([body]), "a.png", library_path, migrated_engine, batch_id="b1")
    again = import_upload(iter([body]), "b.png", library_path, migrated_engine, batch_id="b2")
    assert again.result.new_items == 0
    assert again.result.duplicate_sources == ["b.png"]
    assert again.result.items[0]["outcome"] == "duplicate"
    assert item_count(migrated_engine) == 1
    assert len(list_item_dirs(library_path)) == 1
    item = only_item_meta(migrated_engine, library_path)
    assert [p["origin_path"] for p in item["provenance"]] == ["a.png", "b.png"]
    assert [p["batch_id"] for p in item["provenance"]] == ["b1", "b2"]


def test_web_upload_into_folder_unions_on_duplicate(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Folder drop context unions membership on duplicate re-add."""
    body = png_bytes()
    import_upload(iter([body]), "a.png", library_path, migrated_engine, folder="refs/one")
    import_upload(iter([body]), "a.png", library_path, migrated_engine, folder="refs/two")
    item = only_item_meta(migrated_engine, library_path)
    folder_ids = item["folder_ids"]
    with migrated_engine.connect() as conn:
        from nagame.tables import folders

        got = set(
            conn.execute(select(folders.c.path).where(folders.c.id.in_(folder_ids))).scalars()
        )
    assert got == {"refs/one", "refs/two"}


def test_web_upload_over_cap_aborts_with_no_item_and_no_staging(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Oversized upload: rejected mid-stream, nothing lands, staging cleaned."""
    with pytest.raises(UploadTooLargeError):
        import_upload(
            iter([b"x" * 500, b"y" * 500]),
            "big.png",
            library_path,
            migrated_engine,
            max_bytes=100,
        )
    assert item_count(migrated_engine) == 0
    assert list_item_dirs(library_path) == []
    assert staging_children(library_path) == []


def test_web_upload_refused_at_disk_critical(migrated_engine: Engine, library_path: Path) -> None:
    """At >=85% disk the upload is refused gracefully before any write."""
    with pytest.raises(DiskCriticalError):
        import_upload(
            iter([png_bytes()]),
            "a.png",
            library_path,
            migrated_engine,
            disk_usage=(1000, 900, 100),
        )
    assert item_count(migrated_engine) == 0
    assert staging_children(library_path) == []


# --- URL import: SSRF guard ---------------------------------------------------

GENERIC_URL_ERROR = "url import failed"


class FakeResponse:
    """Transport seam double: status/headers/chunked body + close tracking."""

    def __init__(self, status: int, headers: dict[str, str], chunks: list[bytes]) -> None:
        self.status = status
        self.headers: Mapping[str, str] = headers
        self._chunks = chunks
        self.closed = False

    @property
    def body(self) -> Iterable[bytes]:
        """Yield the canned body chunks."""
        return iter(self._chunks)

    def close(self) -> None:
        """Record close (fetcher must always close)."""
        self.closed = True


class FakeTransport:
    """URL -> canned response routing; records every fetch + timeouts seen."""

    def __init__(self, routes: dict[str, FakeResponse]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, list[str], float, float]] = []

    def __call__(
        self, url: str, ips: list[str], connect_timeout: float, read_timeout: float
    ) -> FakeResponse:
        """Serve the canned route for url, recording the validators' output."""
        self.calls.append((url, list(ips), connect_timeout, read_timeout))
        return self.routes[url]


def fake_resolver(mapping: dict[str, list[str]]):
    """DNS seam double: hostname -> IPs, KeyError-ish failure when unknown."""

    def resolve(host: str, port: int) -> list[str]:
        """Resolve from the canned mapping."""
        if host not in mapping:
            raise OSError(f"unknown host {host}")
        return mapping[host]

    return resolve


def ok_transport(
    body: bytes, url: str = "http://public.example/pic.png", **headers: str
) -> FakeTransport:
    """Single-route 200 transport serving `body`."""
    merged = {"Content-Type": "image/png", "Content-Length": str(len(body)), **headers}
    return FakeTransport({url: FakeResponse(200, merged, [body])})


def test_url_happy_path_passes_timeouts_and_lands_with_provenance(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Public URL fetch lands via pipeline; provenance + source_url carry the URL."""
    transport = ok_transport(png_bytes())
    outcome = import_from_url(
        "http://public.example/pic.png",
        library_path,
        migrated_engine,
        resolver=fake_resolver({"public.example": ["93.184.216.34"]}),
        transport=transport,
        batch_id="url-1",
    )
    assert outcome.result.new_items == 1
    # 5s connect / 30s read timeouts reached the transport untouched.
    assert transport.calls == [("http://public.example/pic.png", ["93.184.216.34"], 5.0, 30.0)]
    item = only_item_meta(migrated_engine, library_path)
    assert item["source_url"] == "http://public.example/pic.png"
    assert item["ext"] == "png"  # sniffed from bytes, not the header
    prov = item["provenance"][0]
    assert prov["source"] == "url_import"
    assert prov["origin_url"] == "http://public.example/pic.png"
    assert prov["batch_id"] == "url-1"
    assert staging_children(library_path) == []


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://10.0.0.5/x.png",
        "http://172.16.0.9/x.png",
        "http://192.168.1.1/x.png",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/x.png",
        "http://0.0.0.0/x.png",
        "http://user:pass@public.example/x.png",
        "http://user@public.example/x.png",
        "ftp://public.example/x.png",
        "file:///etc/passwd",
        "http://public.example:8080/x.png",
        "http://public.example:22/x.png",
        "https://public.example:80/x.png",
        "http:///x.png",
    ],
)
def test_url_ssrf_matrix_literal_hosts_blocked_before_fetch(url: str, tmp_path: Path) -> None:
    """Scheme/port/credential/literal-private shapes never reach the transport."""
    transport = FakeTransport({})
    resolver = fake_resolver({"public.example": ["93.184.216.34"]})
    from nagame.imports import fetch_url_to_staging

    with pytest.raises(UrlImportError) as excinfo:
        fetch_url_to_staging(url, tmp_path / "staging", resolver=resolver, transport=transport)
    assert str(excinfo.value) == GENERIC_URL_ERROR
    assert transport.calls == []


def test_url_dns_to_private_blocked_and_localhost_blocked(tmp_path: Path) -> None:
    """A public name resolving private is blocked; localhost (real DNS) too."""
    from nagame.imports import fetch_url_to_staging

    transport = FakeTransport({})
    with pytest.raises(UrlImportError) as excinfo:
        fetch_url_to_staging(
            "http://sneaky.example/x.png",
            tmp_path / "a",
            resolver=fake_resolver({"sneaky.example": ["10.1.2.3"]}),
            transport=transport,
        )
    assert str(excinfo.value) == GENERIC_URL_ERROR
    # Real resolver: localhost resolves to loopback on any sane host.
    with pytest.raises(UrlImportError):
        fetch_url_to_staging("http://localhost/x.png", tmp_path / "b", transport=transport)
    # Mixed answers: one public + one private IP is still blocked.
    with pytest.raises(UrlImportError):
        fetch_url_to_staging(
            "http://sneaky.example/x.png",
            tmp_path / "c",
            resolver=fake_resolver({"sneaky.example": ["93.184.216.34", "::1"]}),
            transport=transport,
        )
    assert transport.calls == []


def test_url_redirect_to_private_blocked(tmp_path: Path) -> None:
    """Every redirect is re-validated: public -> link-local metadata IP dies."""
    routes = {
        "http://public.example/redir": FakeResponse(
            302, {"Location": "http://169.254.169.254/latest"}, []
        ),
        "http://169.254.169.254/latest": FakeResponse(200, {}, [b"secret"]),
    }
    transport = FakeTransport(routes)
    from nagame.imports import fetch_url_to_staging

    with pytest.raises(UrlImportError) as excinfo:
        fetch_url_to_staging(
            "http://public.example/redir",
            tmp_path / "staging",
            resolver=fake_resolver(
                {"public.example": ["93.184.216.34"], "169.254.169.254": ["169.254.169.254"]}
            ),
            transport=transport,
        )
    assert str(excinfo.value) == GENERIC_URL_ERROR
    assert [c[0] for c in transport.calls] == ["http://public.example/redir"]


def test_url_public_redirect_lands_at_final_url(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Public -> public redirect: provenance/source_url use the final URL."""
    routes = {
        "http://public.example/redir": FakeResponse(
            301, {"Location": "http://cdn.example/real.png"}, []
        ),
        "http://cdn.example/real.png": FakeResponse(
            200, {"Content-Type": "image/png"}, [png_bytes()]
        ),
    }
    outcome = import_from_url(
        "http://public.example/redir",
        library_path,
        migrated_engine,
        resolver=fake_resolver(
            {"public.example": ["93.184.216.34"], "cdn.example": ["93.184.216.35"]}
        ),
        transport=FakeTransport(routes),
    )
    assert outcome.result.new_items == 1
    item = only_item_meta(migrated_engine, library_path)
    assert item["source_url"] == "http://cdn.example/real.png"
    assert item["provenance"][0]["origin_url"] == "http://cdn.example/real.png"
    assert item["submitted_filename"] == "real.png"


def test_url_redirect_loop_over_max_blocked(tmp_path: Path) -> None:
    """More than 3 redirects is refused (generic), transport sees exactly 4 hops."""
    routes = {
        f"http://public.example/hop{i}": FakeResponse(
            302, {"Location": f"http://public.example/hop{i + 1}"}, []
        )
        for i in range(6)
    }
    transport = FakeTransport(routes)
    from nagame.imports import fetch_url_to_staging

    with pytest.raises(UrlImportError):
        fetch_url_to_staging(
            "http://public.example/hop0",
            tmp_path / "staging",
            resolver=fake_resolver({"public.example": ["93.184.216.34"]}),
            transport=transport,
        )
    assert len(transport.calls) == 4  # initial + 3 follows, 4th redirect refused


def test_url_oversized_content_length_and_streamed_body_blocked(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Declared and streamed oversize both abort generically with clean staging."""
    from nagame.imports import UrlLimits, fetch_url_to_staging

    limits = UrlLimits(max_bytes=100)
    resolver = fake_resolver({"public.example": ["93.184.216.34"]})
    # Declared length over cap: body never staged.
    declared = FakeTransport(
        {
            "http://public.example/big.png": FakeResponse(
                200, {"Content-Length": "101"}, [b"x" * 101]
            )
        }
    )
    with pytest.raises(UrlImportError) as excinfo:
        fetch_url_to_staging(
            "http://public.example/big.png",
            tmp_path / "s1",
            limits=limits,
            resolver=resolver,
            transport=declared,
        )
    assert str(excinfo.value) == GENERIC_URL_ERROR
    # Streaming past the cap without a header: partial staged file removed.
    streamed = FakeTransport(
        {"http://public.example/big.png": FakeResponse(200, {}, [b"x" * 60, b"y" * 60])}
    )
    with pytest.raises(UrlImportError) as excinfo2:
        fetch_url_to_staging(
            "http://public.example/big.png",
            tmp_path / "s2",
            limits=limits,
            resolver=resolver,
            transport=streamed,
        )
    assert str(excinfo2.value) == GENERIC_URL_ERROR
    leftovers = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert leftovers == []
    assert item_count(migrated_engine) == 0


def test_url_http_error_and_dns_failure_are_generic(tmp_path: Path) -> None:
    """HTTP 500 and unresolvable hosts collapse to the same generic error."""
    from nagame.imports import fetch_url_to_staging

    with pytest.raises(UrlImportError) as err1:
        fetch_url_to_staging(
            "http://public.example/x.png",
            tmp_path / "a",
            resolver=fake_resolver({"public.example": ["93.184.216.34"]}),
            transport=FakeTransport(
                {"http://public.example/x.png": FakeResponse(500, {}, [b"boom"])}
            ),
        )
    with pytest.raises(UrlImportError) as err2:
        fetch_url_to_staging(
            "http://missing.example/x.png",
            tmp_path / "b",
            resolver=fake_resolver({}),
            transport=FakeTransport({}),
        )
    assert str(err1.value) == str(err2.value) == GENERIC_URL_ERROR


def test_url_duplicate_appends_provenance_and_fills_only_empty_source_url(
    migrated_engine: Engine, library_path: Path
) -> None:
    """Duplicate URL import: provenance appended; source_url filled once, never overwritten."""
    body = png_bytes()
    # First arrival via web upload (no source_url), then URL duplicate fills it.
    import_upload(iter([body]), "a.png", library_path, migrated_engine)
    resolver = fake_resolver(
        {"public.example": ["93.184.216.34"], "cdn.example": ["93.184.216.35"]}
    )
    first = import_from_url(
        "http://public.example/a.png",
        library_path,
        migrated_engine,
        resolver=resolver,
        transport=ok_transport(body, url="http://public.example/a.png"),
    )
    assert first.result.new_items == 0
    item = only_item_meta(migrated_engine, library_path)
    assert item["source_url"] == "http://public.example/a.png"
    assert [p["source"] for p in item["provenance"]] == ["web_upload", "url_import"]
    # Second URL (different origin, same bytes): provenance grows, source_url stays.
    second = import_from_url(
        "http://cdn.example/a.png",
        library_path,
        migrated_engine,
        resolver=resolver,
        transport=ok_transport(body, url="http://cdn.example/a.png"),
    )
    assert second.result.new_items == 0
    item = only_item_meta(migrated_engine, library_path)
    assert item["source_url"] == "http://public.example/a.png"
    assert len(item["provenance"]) == 3
    assert item["provenance"][-1]["origin_url"] == "http://cdn.example/a.png"
    assert item_count(migrated_engine) == 1


def test_url_empty_body_rejected(migrated_engine: Engine, library_path: Path) -> None:
    """A 200 with no bytes is a generic failure, never an empty Item."""
    transport = FakeTransport(
        {"http://public.example/empty.png": FakeResponse(200, {"Content-Length": "0"}, [])}
    )
    with pytest.raises(UrlImportError):
        import_from_url(
            "http://public.example/empty.png",
            library_path,
            migrated_engine,
            resolver=fake_resolver({"public.example": ["93.184.216.34"]}),
            transport=transport,
        )
    assert item_count(migrated_engine) == 0
    assert staging_children(library_path) == []


# --- Zip import: quotas + per-entry isolation ----------------------------------


def make_zip(
    path: Path, entries: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED
) -> Path:
    """Write a zip archive with the given entry bytes."""
    with zipfile.ZipFile(path, "w", compression=compression) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def zip_import_sha_present(engine: Engine, data: bytes) -> bool:
    """True when an Item with data's sha256 exists in the projection."""
    sha = hashlib.sha256(data).hexdigest()
    with engine.connect() as conn:
        return conn.execute(select(items).where(items.c.sha256 == sha)).first() is not None


def test_zip_import_preserves_structure_and_stamps_provenance(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Zip members land like a folder import; provenance is zip_import + member path."""
    archive = make_zip(
        tmp_path / "archive.zip",
        {"photos/one.png": png_bytes(1, 1), "photos/two.png": png_bytes(2, 2), "empty/": b""},
    )
    outcome = import_zip(archive, library_path, migrated_engine, batch_id="zip-1")
    assert outcome.result.new_items == 2
    assert outcome.result.errors == []
    from nagame.tables import folders

    with migrated_engine.connect() as conn:
        folder_paths = set(conn.execute(select(folders.c.path)).scalars())
    assert folder_paths == {"photos", "empty"}
    # Every item carries zip provenance naming its member.
    with migrated_engine.connect() as conn:
        rows = conn.execute(select(items.c.provenance)).scalars().all()
    origins = sorted(p[0]["origin_path"] for p in rows)
    assert origins == ["archive.zip!photos/one.png", "archive.zip!photos/two.png"]
    assert all(p[0]["source"] == "zip_import" for p in rows)
    assert staging_children(library_path) == []


def test_zip_traversal_and_absolute_entries_rejected_good_entry_lands(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """`..`/absolute members are rejected per-entry; they never touch disk outside staging."""
    archive = make_zip(
        tmp_path / "evil.zip",
        {
            "../evil.png": png_bytes(9, 9),
            "/abs.png": png_bytes(8, 8),
            "a/../../evil2.png": png_bytes(7, 7),
            "ok/good.png": png_bytes(1, 1),
        },
    )
    outcome = import_zip(archive, library_path, migrated_engine)
    assert outcome.result.new_items == 1
    reasons = {(e["path"], e["reason"]) for e in outcome.result.errors}
    assert ("../evil.png", "traversal_rejected") in reasons
    assert ("/abs.png", "traversal_rejected") in reasons
    assert ("a/../../evil2.png", "traversal_rejected") in reasons
    assert not (tmp_path / "evil.png").exists()
    assert not zip_import_sha_present(migrated_engine, png_bytes(9, 9))
    assert zip_import_sha_present(migrated_engine, png_bytes(1, 1))
    assert staging_children(library_path) == []


def test_zip_symlink_and_nested_zip_rejected_per_entry(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Symlink members and nested zips (by name or magic) are rejected; siblings land."""
    inner = tmp_path / "inner.zip"
    make_zip(inner, {"x.png": png_bytes(5, 5)})
    archive = tmp_path / "outer.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("good.png", png_bytes(1, 1))
        zf.writestr("inner.zip", inner.read_bytes())
        zf.writestr("sneaky.bin", inner.read_bytes())  # zip magic, innocent name
        link = zipfile.ZipInfo("link.png")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        zf.writestr(link, b"/etc/passwd")
    outcome = import_zip(archive, library_path, migrated_engine)
    assert outcome.result.new_items == 1
    reasons = {e["path"]: e["reason"] for e in outcome.result.errors}
    assert reasons["link.png"] == "symlink_rejected"
    assert reasons["inner.zip"] == "nested_zip_rejected"
    assert reasons["sneaky.bin"] == "nested_zip_rejected"
    assert not zip_import_sha_present(migrated_engine, png_bytes(5, 5))
    assert staging_children(library_path) == []


def test_zip_ratio_bomb_entry_rejected_sibling_lands_no_orphan(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """A >100:1 entry is refused without extracting; the good sibling still lands."""
    bomb = b"\x00" * 300_000
    archive = make_zip(
        tmp_path / "bomb.zip",
        {"good.png": png_bytes(1, 1), "bomb.bin": bomb},
        compression=zipfile.ZIP_DEFLATED,
    )
    outcome = import_zip(archive, library_path, migrated_engine)
    assert outcome.result.new_items == 1
    reasons = {e["path"]: e["reason"] for e in outcome.result.errors}
    assert reasons["bomb.bin"] == "ratio_exceeded"
    assert not zip_import_sha_present(migrated_engine, bomb)
    assert len(list_item_dirs(library_path)) == 1
    assert staging_children(library_path) == []


def test_zip_cumulative_quota_rejects_later_entries_partial_file_removed(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Cumulative uncompressed quota: first entry lands, over-quota entries rejected."""
    one, two, three = png_bytes(1, 1), png_bytes(2, 2), png_bytes(3, 3)
    archive = make_zip(tmp_path / "quota.zip", {"one.png": one, "two.png": two, "three.png": three})
    limits = ZipLimits(max_uncompressed_bytes=len(one) + len(two))
    outcome = import_zip(archive, library_path, migrated_engine, limits=limits)
    assert outcome.result.new_items == 2
    reasons = {e["path"]: e["reason"] for e in outcome.result.errors}
    assert reasons == {"three.png": "quota_exceeded"}
    assert not zip_import_sha_present(migrated_engine, three)
    assert staging_children(library_path) == []


def test_zip_entry_count_quota_rejects_whole_archive(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Entry-count over quota is a whole-archive refusal: nothing lands."""
    archive = make_zip(
        tmp_path / "many.zip",
        {"a.png": png_bytes(1, 1), "b.png": png_bytes(2, 2), "c.png": png_bytes(3, 3)},
    )
    with pytest.raises(ZipImportError):
        import_zip(archive, library_path, migrated_engine, limits=ZipLimits(max_entries=2))
    assert item_count(migrated_engine) == 0
    assert staging_children(library_path) == []


def test_zip_corrupt_entry_isolated_sibling_lands(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """CRC-corrupt member fails per-entry; its partial bytes never become an Item."""
    good, bad = png_bytes(1, 1), png_bytes(2, 2)
    archive = make_zip(
        tmp_path / "corrupt.zip",
        {"bad.png": bad, "good.png": good},
        compression=zipfile.ZIP_STORED,
    )
    raw = bytearray(archive.read_bytes())
    offset = raw.find(bad[:20])
    assert offset > 0
    raw[offset] ^= 0xFF
    archive.write_bytes(bytes(raw))
    outcome = import_zip(archive, library_path, migrated_engine)
    assert outcome.result.new_items == 1
    reasons = {e["path"]: e["reason"] for e in outcome.result.errors}
    assert reasons == {"bad.png": "unreadable_entry"}
    assert not zip_import_sha_present(migrated_engine, bad)
    assert staging_children(library_path) == []


def test_zip_not_an_archive_rejected_whole(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """A non-zip file is a whole-archive refusal with no Items."""
    fake = tmp_path / "fake.zip"
    fake.write_bytes(png_bytes())
    with pytest.raises(ZipImportError):
        import_zip(fake, library_path, migrated_engine)
    assert item_count(migrated_engine) == 0
    assert staging_children(library_path) == []


def test_zip_duplicate_member_appends_provenance(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Zip member identical to an existing Item appends zip provenance to it."""
    body = png_bytes(4, 4)
    import_upload(iter([body]), "first.png", library_path, migrated_engine)
    archive = make_zip(tmp_path / "dup.zip", {"again.png": body})
    outcome = import_zip(archive, library_path, migrated_engine)
    assert outcome.result.new_items == 0
    assert outcome.result.duplicate_sources == ["again.png"]
    item = only_item_meta(migrated_engine, library_path)
    assert item["provenance"][-1]["source"] == "zip_import"
    assert item["provenance"][-1]["origin_path"] == "dup.zip!again.png"
    assert item_count(migrated_engine) == 1


def test_zip_folder_prefix_and_disk_critical_refusal(
    migrated_engine: Engine, library_path: Path, tmp_path: Path
) -> None:
    """Folder prefix nests members; disk-critical refuses before extraction."""
    archive = make_zip(tmp_path / "a.zip", {"one.png": png_bytes(1, 1)})
    with pytest.raises(DiskCriticalError):
        import_zip(archive, library_path, migrated_engine, disk_usage=(1000, 950, 50))
    assert item_count(migrated_engine) == 0
    outcome = import_zip(archive, library_path, migrated_engine, folder="drops/batch")
    assert outcome.result.new_items == 1
    item = only_item_meta(migrated_engine, library_path)
    from nagame.tables import folders

    with migrated_engine.connect() as conn:
        got = set(
            conn.execute(
                select(folders.c.path).where(folders.c.id.in_(item["folder_ids"]))
            ).scalars()
        )
    assert got == {"drops/batch"}


def test_pinned_transport_real_socket_roundtrip() -> None:
    """The real pinned-IP transport serves bytes over a loopback socket.

    The SSRF validator correctly refuses loopback URLs through the public
    seam, so this exercises the transport plumbing directly (deliberate
    validator bypass) against a local test server on an ephemeral port.
    """
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        """Serve one PNG at /x.png, 404 elsewhere."""

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler API name
            """Respond with the PNG fixture or 404."""
            if self.path == "/x.png":
                body = png_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            """Silence test-server logging."""
            _ = (format, args)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        response = imports._pinned_transport(
            f"http://127.0.0.1:{port}/x.png", ["127.0.0.1"], 5.0, 30.0
        )
        try:
            assert response.status == 200
            assert b"".join(response.body) == png_bytes()
        finally:
            response.close()
    finally:
        server.shutdown()
        server.server_close()
