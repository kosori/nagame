"""Relative-date `last` op seam (#30): execution-time windows, calendar clamping.

Cutoff expectations below are hand-computed literals from the pinned
semantics (column >= now-amount*unit AND column <= now, UTC), never derived
by re-running the implementation's subtraction.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert, text

from nagame.search import (
    SearchValidationError,
    create_smart_folder,
    facet_counts,
    get_smart_folder,
    normalize_query,
    parse_query,
    run_smart_folder,
    search_items,
)
from nagame.store import new_ulid
from nagame.tables import items


def dt(iso: str) -> datetime:
    """Aware UTC datetime from an ISO string."""
    return datetime.fromisoformat(iso).replace(tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_db(migrated_engine: Engine) -> None:
    """Truncate projection + SmartFolders between relative-date tests."""
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE smart_folders, item_tags, item_folders, item_ai_state, embeddings, "
                "item_text, tags, tag_aliases, tag_groups, jobs, events, items, folders, "
                "models RESTART IDENTITY CASCADE"
            )
        )


def insert_item(
    engine: Engine,
    *,
    title: str = "Relative",
    imported_at: datetime | None = None,
    taken_at: datetime | None = None,
) -> str:
    """Insert one live Item projection row; return its id."""
    item_id = new_ulid()
    stamp = dt("2024-01-01T00:00:00")
    with engine.begin() as conn:
        conn.execute(
            insert(items).values(
                id=item_id,
                sha256=(item_id * 3)[:64].lower().replace("o", "0"),
                ext="jpg",
                mime="image/jpeg",
                size_bytes=1000,
                title=title,
                submitted_filename=f"{title}.jpg",
                filename_mismatch=False,
                provenance=[],
                media={"kind": "image", "previewable": True},
                preview_status="ready",
                folder_ids=[],
                created_at=imported_at or stamp,
                imported_at=imported_at or stamp,
                taken_at=taken_at,
                deleted_at=None,
            )
        )
    return item_id


def ids_of(page) -> set[str]:
    """Item id set of a search page."""
    return {str(i["id"]) for i in page.items}


def last_query(amount: int, unit: str, field: str = "date_added") -> dict:
    """One AST with a single `last` cond on a date field."""
    return {
        "schema_version": 1,
        "scope": {"kind": "library"},
        "all": [{"field": field, "op": "last", "value": {"amount": amount, "unit": unit}}],
        "any": [],
        "none": [],
    }


LAST7 = {"amount": 7, "unit": "day"}


def test_last_day_boundary_inclusion_at_injected_now(migrated_engine: Engine) -> None:
    e = migrated_engine
    now = dt("2024-06-15T12:00:00")
    cutoff = dt("2024-06-08T12:00:00")  # now - 7 days, hand-computed
    at_cutoff = insert_item(e, title="AtCutoff", imported_at=cutoff)
    insert_item(e, title="BeforeCutoff", imported_at=cutoff - timedelta(seconds=1))
    at_now = insert_item(e, title="AtNow", imported_at=now)
    insert_item(e, title="Future", imported_at=now + timedelta(seconds=1))

    page = search_items(e, last_query(7, "day"), now=now)
    assert ids_of(page) == {at_cutoff, at_now}
    assert facet_counts(e, last_query(7, "day"), now=now)["total"] == 2

    # normalize keeps the relative shape verbatim; it must not freeze a window.
    normalized = normalize_query(last_query(7, "day"))
    assert normalized["schema_version"] == 1
    assert normalized["all"] == [
        {"field": "date_added", "op": "last", "value": {"amount": 7, "unit": "day"}}
    ]


def test_last_per_unit_cutoffs(migrated_engine: Engine) -> None:
    e = migrated_engine
    now = dt("2024-06-15T12:00:00")
    year_exact = insert_item(e, title="YearExact", imported_at=dt("2022-06-15T12:00:00"))
    insert_item(e, title="YearBefore", imported_at=dt("2022-06-15T12:00:00") - timedelta(seconds=1))
    month_exact = insert_item(e, title="MonthExact", imported_at=dt("2024-03-15T12:00:00"))
    week_exact = insert_item(e, title="WeekExact", imported_at=dt("2024-06-01T12:00:00"))
    day_exact = insert_item(e, title="DayExact", imported_at=dt("2024-06-13T12:00:00"))
    at_now = insert_item(e, title="AtNow", imported_at=now)

    assert ids_of(search_items(e, last_query(2, "day"), now=now)) == {day_exact, at_now}
    assert ids_of(search_items(e, last_query(2, "week"), now=now)) == {
        week_exact,
        day_exact,
        at_now,
    }
    assert ids_of(search_items(e, last_query(3, "month"), now=now)) == {
        month_exact,
        week_exact,
        day_exact,
        at_now,
    }
    assert ids_of(search_items(e, last_query(2, "year"), now=now)) == {
        year_exact,
        month_exact,
        week_exact,
        day_exact,
        at_now,
    }


def test_last_month_clamps_jan31_and_mar31(migrated_engine: Engine) -> None:
    e = migrated_engine
    # Jan 31 minus 1 month = Dec 31 previous year (same day-of-month exists).
    jan_now = dt("2024-01-31T09:00:00")
    dec_exact = insert_item(e, title="DecExact", imported_at=dt("2023-12-31T09:00:00"))
    insert_item(e, title="DecBefore", imported_at=dt("2023-12-31T09:00:00") - timedelta(seconds=1))
    assert ids_of(search_items(e, last_query(1, "month"), now=jan_now)) == {dec_exact}

    # Mar 31 minus 1 month clamps to Feb 29 in leap year 2024 (Feb has no 31st).
    mar_now = dt("2024-03-31T09:00:00")
    feb_exact = insert_item(e, title="FebExact", imported_at=dt("2024-02-29T09:00:00"))
    page = search_items(e, last_query(1, "month"), now=mar_now)
    assert ids_of(page) == {feb_exact}  # Dec31 items fall before the Feb29 cutoff


def test_last_year_leap_day_clamps_to_feb28(migrated_engine: Engine) -> None:
    e = migrated_engine
    now = dt("2024-02-29T12:00:00")  # leap day; minus 1 year = 2023-02-28 (2023 not leap)
    exact = insert_item(e, title="LeapExact", imported_at=dt("2023-02-28T12:00:00"))
    insert_item(e, title="LeapBefore", imported_at=dt("2023-02-28T12:00:00") - timedelta(seconds=1))
    at_now = insert_item(e, title="LeapNow", imported_at=now)
    assert ids_of(search_items(e, last_query(1, "year"), now=now)) == {exact, at_now}


def test_last_on_date_taken_excludes_null(migrated_engine: Engine) -> None:
    e = migrated_engine
    now = dt("2024-06-15T12:00:00")
    recent_import = dt("2024-06-15T12:00:00")
    taken_recent = insert_item(
        e, title="TakenRecent", imported_at=recent_import, taken_at=dt("2024-06-10T12:00:00")
    )
    insert_item(e, title="TakenNull", imported_at=recent_import, taken_at=None)
    insert_item(
        e, title="TakenFuture", imported_at=recent_import, taken_at=dt("2024-06-16T12:00:00")
    )
    page = search_items(e, last_query(7, "day", field="date_taken"), now=now)
    assert ids_of(page) == {taken_recent}


@pytest.mark.parametrize(
    "value",
    [
        {"amount": 0, "unit": "day"},
        {"amount": -1, "unit": "day"},
        {"amount": True, "unit": "day"},
        {"amount": 1.5, "unit": "day"},
        {"amount": "7", "unit": "day"},
        {"amount": None, "unit": "day"},
        {"amount": 7, "unit": "hour"},
        {"amount": 7, "unit": "days"},
        {"amount": 7, "unit": "DAY"},
        {"amount": 7, "unit": ""},
        {"amount": 7, "unit": None},
        {"amount": 7},
        {"unit": "day"},
        {},
        {"amount": 7, "unit": "day", "extra": 1},
        "2024-06-08",
        7,
        None,
        ["2024-06-08", "2024-06-15"],
    ],
)
def test_last_invalid_shapes_rejected(value) -> None:
    """Bad amount/unit/keys/non-int amounts are validation errors (HTTP 422)."""
    bad = {
        "schema_version": 1,
        "scope": {"kind": "library"},
        "all": [{"field": "date_added", "op": "last", "value": value}],
        "any": [],
        "none": [],
    }
    with pytest.raises(SearchValidationError):
        parse_query(bad)


@pytest.mark.parametrize(
    "field,op,value",
    [
        ("date_added", "eq", LAST7),
        ("date_taken", "between", LAST7),
        ("date_added", "gte", LAST7),
        ("dims_w", "last", LAST7),
        ("title", "last", LAST7),
    ],
)
def test_last_combined_shapes_rejected(field: str, op: str, value) -> None:
    """`last` value under other ops / on non-date fields stays rejected."""
    bad = {
        "schema_version": 1,
        "scope": {"kind": "library"},
        "all": [{"field": field, "op": op, "value": value}],
        "any": [],
        "none": [],
    }
    with pytest.raises(SearchValidationError):
        parse_query(bad)


def test_smart_folder_last_window_shifts_with_injected_now(
    migrated_engine: Engine, library_path: Path
) -> None:
    e = migrated_engine
    now1 = dt("2024-06-15T12:00:00")
    now2 = dt("2024-06-20T12:00:00")
    in_first = insert_item(e, title="InFirst", imported_at=dt("2024-06-10T12:00:00"))
    in_second_a = insert_item(e, title="InSecondA", imported_at=dt("2024-06-18T12:00:00"))
    in_second_b = insert_item(e, title="InSecondB", imported_at=dt("2024-06-19T12:00:00"))
    insert_item(e, title="Ancient", imported_at=dt("2024-06-01T12:00:00"))

    record = create_smart_folder(library_path, e, "Recent week", last_query(7, "day"), now=now1)
    # Persisted AST stays relative (schema_version 1, no frozen dates).
    assert record.query["schema_version"] == 1
    assert record.query["all"][0]["value"] == LAST7
    assert record.cached_count == 1  # only InFirst is in [Jun8, Jun15]

    assert ids_of(run_smart_folder(e, record.id, now=now1)) == {in_first}
    # Same persisted AST, later execution instant: window is [Jun13, Jun20].
    assert ids_of(run_smart_folder(e, record.id, now=now2)) == {in_second_a, in_second_b}
    assert get_smart_folder(e, record.id, now=now1).live_count == 1
    assert get_smart_folder(e, record.id, now=now2).live_count == 2
