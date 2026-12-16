"""Search service: canonical Query AST, compiler, facets, SmartFolders (#9).

One query model everywhere: the same AST drives `POST /search`, facet
counts, SmartFolder runs (persisted ASTs, endpoint day 1), future shares
and the future MCP adapter. There is exactly one compiler
(`_compile_query`) turning an AST into SQLAlchemy clauses over the items
projection; facets reuse the same compiled clause with narrower selects.

Canonical AST (schema_version 1, persisted ASTs migratable via
`migrate_ast`, currently a stub chain with no v0->v1 migration)::

    {"schema_version": 1, "scope": {"kind": "library"},
     "all": [Cond|Group, ...], "any": [...], "none": [...]}
    Cond  = {"field": ..., "op": ..., "value": ...}
    Group = {"all": [...]} | {"any": [...]} | {"none": [...]}   (nestable)

`all`=AND, `any`=OR, `none`=AND-of-NOT. Scope is library-wide or one
Folder subtree (`{"kind": "subtree", "folder_id": ...}`). Trashed Items
(`deleted_at` set) never match. See `_validate_semantics` for the v1
field/op table.

Relative dates (#30): date fields also accept op `last` with value exactly
`{"amount": int>0, "unit": "day"|"week"|"month"|"year"}`, meaning
`column >= now-amount*unit AND column <= now` evaluated at execution (the
injectable `now` threaded through the compile/search entry points, default
real UTC now; `normalize_query` never freezes it, so persisted SmartFolder
ASTs with `last` evaluate their window per run). This is additive within
schema_version 1: a previous binary rejects the unknown `last` op loudly
(SearchValidationError) — accepted downgrade caveat, no migration.

Reserved fields (`color`, `semantic`, `similar[:<id>]`, `ocr_text`,
`has_text`, `phash`) parse-validate (they are part of the v1 AST shape)
but execution raises `UnsupportedFieldError` until the v1.5 AI tickets
implement them. They are never silently ignored.

Keyword execution: generated `items.search_tsv` (Title + submitted
filename + canonical tag names in tags_text, weights A/B/B) via
`plainto_tsquery('simple', ...)`, OR pg_trgm substring (ILIKE over GIN
trgm indexes) on title/filename/tags_text. TagAlias terms in tag
conditions and keyword tokens resolve transitively to canonical tags at
query time. OCR text is never mixed into the Item tsv (separate
`item_text` path, reserved).

Pagination is keyset on `(sort_key, id)` with an opaque cursor; the
cursor carries its sort so a mismatched reuse is rejected. Sorting is a
request parameter, not part of the persisted AST or any query key.
Density/view never enter the AST (query-key contract).
"""

import base64
import calendar
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import (
    Engine,
    String,
    and_,
    asc,
    desc,
    false,
    func,
    insert,
    not_,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import Connection
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import BindParameter

from nagame.store import load_registry, mutate_registry, new_ulid
from nagame.tables import folders, item_folders, items, smart_folders, tags
from nagame.tables import item_tags as item_tags_table
from nagame.taxonomy import (
    AliasCycleError,
    TaxonomyError,
    resolve_tag_id_conn,
    resolve_tag_term_conn,
    subtree_folder_ids,
)

CURRENT_SCHEMA_VERSION = 1
DEFAULT_LIMIT = 50
MAX_LIMIT = 500
SORTS = ("created_desc", "created_asc", "title_desc", "title_asc")
TRASH_SORTS = ("deleted_desc", "deleted_asc", "title_asc", "title_desc")

RESERVED_FIELDS = frozenset({"color", "semantic", "ocr_text", "has_text", "phash", "similar"})
NUMERIC_OPS = frozenset({"eq", "gte", "lte", "gt", "lt", "between"})
DATE_OPS = frozenset({"eq", "gte", "lte", "gt", "lt", "between", "last"})
LAST_UNITS = frozenset({"day", "week", "month", "year"})

TYPE_GROUPS: dict[str, frozenset[str]] = {
    "image": frozenset(
        {
            "jpg",
            "jpeg",
            "png",
            "gif",
            "webp",
            "avif",
            "svg",
            "heic",
            "heif",
            "jxl",
            "bmp",
            "tif",
            "tiff",
        }
    ),
    "video": frozenset({"mp4", "mov", "webm", "mkv", "avi"}),
    "audio": frozenset({"mp3", "wav", "flac", "ogg", "m4a"}),
    "pdf": frozenset({"pdf"}),
}


class SearchError(ValueError):
    """Base error for search failures."""


class SearchValidationError(SearchError):
    """AST/request is malformed (unknown field/op, bad value, bad cursor)."""


class UnsupportedSchemaVersionError(SearchValidationError):
    """Persisted AST schema_version has no migration path to current."""


class UnsupportedFieldError(SearchValidationError):
    """Reserved v1.5 field used at execution time (parse-valid until run)."""

    def __init__(self, field: str) -> None:
        """Reserved field rejected at execution (v1.5 implements execution)."""
        self.field = field
        super().__init__(
            f"search field {field!r} is reserved and not executable in v1 "
            "(color/semantic/ocr_text/has_text/phash/similar land in v1.5)"
        )


class SearchNotFoundError(SearchError):
    """Scope Folder does not exist."""


class SmartFolderNotFoundError(SearchError):
    """SmartFolder id does not exist."""


class Cond(BaseModel):
    """One leaf condition: field + op + value."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    field: str
    op: str
    value: Any = None


class Group(BaseModel):
    """Nested condition group: exactly one of all/any/none."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    all_: list["Node"] | None = Field(default=None, alias="all")
    any_: list["Node"] | None = Field(default=None, alias="any")
    none_: list["Node"] | None = Field(default=None, alias="none")

    @model_validator(mode="after")
    def _exactly_one_group_key(self) -> "Group":
        """A Group carries exactly one of all/any/none."""
        present = [k for k in ("all_", "any_", "none_") if getattr(self, k) is not None]
        if len(present) != 1:
            raise ValueError("group must carry exactly one of all/any/none")
        return self


Node = Cond | Group


class Scope(BaseModel):
    """Search scope: whole library, or one Folder subtree."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    kind: Literal["library", "subtree"] = "library"
    folder_id: str | None = None

    @model_validator(mode="after")
    def _subtree_requires_folder(self) -> "Scope":
        """subtree needs a folder_id; library must not carry one."""
        if self.kind == "subtree" and not (self.folder_id and self.folder_id.strip()):
            raise ValueError("subtree scope requires folder_id")
        if self.kind == "library" and self.folder_id:
            raise ValueError("library scope must not carry folder_id")
        return self


class QueryAST(BaseModel):
    """Canonical query: all/any/none node lists + scope + schema_version."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_version: int = CURRENT_SCHEMA_VERSION
    scope: Scope = Field(default_factory=Scope)
    all_: list[Node] = Field(default_factory=list, alias="all")
    any_: list[Node] = Field(default_factory=list, alias="any")
    none_: list[Node] = Field(default_factory=list, alias="none")


Group.model_rebuild()
QueryAST.model_rebuild()


@dataclass(frozen=True)
class SearchPage:
    """One cursor page plus the total count of the full filtered set."""

    items: list[dict[str, Any]]
    total: int
    next_cursor: str | None = None


@dataclass(frozen=True)
class TrashPage:
    """One offset page of trashed Items plus the filtered total."""

    items: list[dict[str, Any]]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class SmartFolderRecord:
    """One persisted SmartFolder: name + canonical Query AST + cached count.

    `live_count`/`count_stale` are computed on read (never persisted):
    stale iff never refreshed or the live total moved from the cached one.
    """

    id: str
    name: str
    query: dict[str, Any]
    cached_count: int | None = None
    count_refreshed_at: Any = None
    created_at: Any = None
    updated_at: Any = None
    live_count: int | None = None
    count_stale: bool | None = None


# --- AST migration stub, parsing, normalization --------------------------------
#
# Migration stub: when schema_version 2 lands, register {1: _migrate_v1_to_v2}
# here; migrate_ast walks the chain. Today v1 is current and any other
# version is explicitly unsupported (never silently reinterpreted).

_AST_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def migrate_ast(data: Mapping[str, Any]) -> dict[str, Any]:
    """Migrate a persisted AST dict to the current schema_version (stub chain)."""
    if not isinstance(data, Mapping):
        raise SearchValidationError("query AST must be an object")
    version = data.get("schema_version")
    if version is None:
        raise SearchValidationError("query AST requires schema_version")
    if type(version) is not int:
        raise SearchValidationError("schema_version must be an integer")
    current: dict[str, Any] = json.loads(json.dumps(dict(data), default=str))
    while version < CURRENT_SCHEMA_VERSION:
        step = _AST_MIGRATIONS.get(version)
        if step is None:
            raise UnsupportedSchemaVersionError(
                f"no migration from schema_version {version} to {CURRENT_SCHEMA_VERSION}"
            )
        current = step(current)
        version += 1
        current["schema_version"] = version
    if version != CURRENT_SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"unsupported schema_version {version} (current {CURRENT_SCHEMA_VERSION})"
        )
    return current


def _is_reserved(field: str) -> bool:
    """True for v1.5-reserved fields (including similar:<id> spellings)."""
    lowered = field.strip().lower()
    return lowered in RESERVED_FIELDS or any(
        lowered.startswith(f"{name}:") for name in RESERVED_FIELDS
    )


def _check_number(value: Any, field: str) -> None:
    """Value must be a real number (bool is not a number here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SearchValidationError(f"{field} value must be a number")


def _parse_date_value(value: Any, field: str) -> tuple[datetime, bool]:
    """Parse an ISO date/datetime; returns (moment, was_date_only)."""
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)), False
    if not isinstance(value, str) or not value.strip():
        raise SearchValidationError(f"{field} value must be an ISO date/datetime")
    text_value = value.strip()
    try:
        if "T" not in text_value and " " not in text_value:
            parsed_date = datetime.combine(
                datetime.fromisoformat(text_value).date(), time.min, tzinfo=UTC
            )
            return parsed_date, True
        parsed = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SearchValidationError(f"{field} value is not a valid ISO date/datetime") from exc
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)), False


def _resolve_now(now: datetime | None) -> datetime:
    """Injected execution instant normalized to UTC, or real UTC now."""
    if now is None:
        return datetime.now(UTC)
    if not isinstance(now, datetime):
        raise SearchValidationError("now must be a datetime")
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _check_last_value(value: Any, field: str) -> tuple[int, str]:
    """`last` value is exactly {amount: int>0, unit: day|week|month|year}."""
    if not isinstance(value, Mapping) or set(value.keys()) != {"amount", "unit"}:
        raise SearchValidationError(f"{field} last requires exactly {{amount, unit}}")
    amount = value["amount"]
    if type(amount) is not int or amount <= 0:
        raise SearchValidationError(f"{field} last amount must be a positive integer")
    unit = value["unit"]
    if not isinstance(unit, str) or unit not in LAST_UNITS:
        raise SearchValidationError(f"{field} last unit must be day|week|month|year")
    return amount, unit


def _subtract_months(moment: datetime, months: int) -> datetime:
    """Calendar month subtraction in UTC with day-clamping (Jan31-1mo, Feb29-1y)."""
    total_months = moment.year * 12 + (moment.month - 1) - months
    if total_months < 12:
        return datetime.min.replace(tzinfo=UTC)
    year, month_index = divmod(total_months, 12)
    day = min(moment.day, calendar.monthrange(year, month_index + 1)[1])
    return moment.replace(year=year, month=month_index + 1, day=day)


def _last_cutoff(value: Any, field: str, now: datetime) -> datetime:
    """Start of the `last` window: now minus amount*unit (calendar months/years)."""
    amount, unit = _check_last_value(value, field)
    if unit == "month":
        return _subtract_months(now, amount)
    if unit == "year":
        return _subtract_months(now, amount * 12)
    try:
        delta = timedelta(days=amount) if unit == "day" else timedelta(weeks=amount)
        return now - delta
    except OverflowError:
        return datetime.min.replace(tzinfo=UTC)


def _check_date_value(value: Any, field: str, op: str) -> None:
    """Date ops take one moment, [lo, hi] for between, or a window for last."""
    if op == "last":
        _check_last_value(value, field)
        return
    if op == "between":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise SearchValidationError(f"{field} between requires [from, to]")
        lo, _ = _parse_date_value(value[0], field)
        hi, _ = _parse_date_value(value[1], field)
        if lo > hi:
            raise SearchValidationError(f"{field} between requires from <= to")
        return
    _parse_date_value(value, field)


def _check_str(value: Any, field: str) -> str:
    """Value must be a non-empty string."""
    if not isinstance(value, str) or not value.strip():
        raise SearchValidationError(f"{field} value must be a non-empty string")
    return value


def _check_str_list(value: Any, field: str) -> list[str]:
    """Value must be a non-empty list of non-empty strings."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)) or not value:
        raise SearchValidationError(f"{field} value must be a non-empty list of strings")
    return [_check_str(v, field) for v in value]


def _validate_cond(cond: Cond) -> None:
    """Field/op/value contract for one Cond (reserved fields only shape-check)."""
    field = cond.field.strip().lower() if isinstance(cond.field, str) else ""
    if not field:
        raise SearchValidationError("cond field must be a non-empty string")
    if not isinstance(cond.op, str) or not cond.op.strip():
        raise SearchValidationError(f"{field} op must be a non-empty string")
    op = cond.op.strip().lower()
    cond.field = field
    cond.op = op
    if _is_reserved(field):
        return  # parse-validates; execution rejects (see _assert_supported)
    value = cond.value
    if field == "keyword":
        if op not in {"contains", "matches"}:
            raise SearchValidationError(f"keyword op must be contains|matches, got {op!r}")
        if len(_check_str(value, field)) > 512:
            raise SearchValidationError("keyword value exceeds 512 characters")
    elif field in {"title", "name"}:
        if op not in {"contains", "equals", "starts_with"}:
            raise SearchValidationError(f"{field} op not supported: {op!r}")
        _check_str(value, field)
    elif field == "tags":
        if op not in {"any", "all", "lacks"}:
            raise SearchValidationError(f"tags op must be any|all|lacks, got {op!r}")
        terms = _check_str_list(value, field)
        if any(len(t.strip()) > 256 for t in terms):
            raise SearchValidationError("tag terms exceed 256 characters")
    elif field == "folder":
        if op not in {"in", "in_subtree", "not_in"}:
            raise SearchValidationError(f"folder op not supported: {op!r}")
        _check_str_list(value, field)
    elif field == "type":
        if op not in {"is", "is_not", "in"}:
            raise SearchValidationError(f"type op not supported: {op!r}")
        if isinstance(value, str):
            _check_str(value, field)
        else:
            _check_str_list(value, field)
    elif field in {"ext", "mime", "kind"}:
        if op not in {"is", "is_not", "in"}:
            raise SearchValidationError(f"{field} op not supported: {op!r}")
        if isinstance(value, list):
            _check_str_list(value, field)
        else:
            _check_str(value, field)
    elif field in {"dims_w", "dims_h", "size", "duration_ms", "rating"}:
        if op not in NUMERIC_OPS:
            raise SearchValidationError(f"{field} op must be eq|gte|lte|gt|lt|between, got {op!r}")
        if op == "between":
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise SearchValidationError(f"{field} between requires [lo, hi]")
            _check_number(value[0], field)
            _check_number(value[1], field)
            if value[0] > value[1]:
                raise SearchValidationError(f"{field} between requires lo <= hi")
        else:
            _check_number(value, field)
    elif field == "shape":
        if op not in {"is", "is_not"}:
            raise SearchValidationError(f"shape op must be is|is_not, got {op!r}")
        if _check_str(value, field).strip().lower() not in {"landscape", "portrait", "square"}:
            raise SearchValidationError("shape value must be landscape|portrait|square")
    elif field in {"date_added", "date_taken"}:
        if op not in DATE_OPS:
            raise SearchValidationError(f"{field} op not supported: {op!r}")
        _check_date_value(value, field, op)
    elif field == "source_domain":
        if op not in {"is", "is_not", "contains"}:
            raise SearchValidationError(f"source_domain op not supported: {op!r}")
        _check_str(value, field)
        cond.value = str(value).strip().lower()
    elif field == "favorite":
        if op != "is":
            raise SearchValidationError("favorite op must be is")
        if type(value) is not bool:
            raise SearchValidationError("favorite value must be a boolean")
    elif field in {"media", "exif"}:
        if op not in {"eq", "ne"}:
            raise SearchValidationError(f"{field} op must be eq|ne, got {op!r}")
        if not isinstance(value, Mapping) or "key" not in value:
            raise SearchValidationError("media value must be {key, value}")
        _check_str(value.get("key"), field)
    else:
        raise SearchValidationError(f"unknown search field: {field!r}")


def _validate_node(node: Node) -> None:
    """Validate every Cond in a node tree (groups recurse)."""
    if isinstance(node, Cond):
        _validate_cond(node)
        return
    for children in (node.all_, node.any_, node.none_):
        if children:
            for child in children:
                _validate_node(child)


def _validate_semantics(ast: QueryAST) -> QueryAST:
    """Validate all conditions of a parsed AST; returns it unchanged."""
    for children in (ast.all_, ast.any_, ast.none_):
        for node in children:
            _validate_node(node)
    return ast


def parse_query(data: Mapping[str, Any] | QueryAST) -> QueryAST:
    """Parse (+migrate for dicts) and semantically validate a Query AST."""
    if isinstance(data, QueryAST):
        return _validate_semantics(data)
    if not isinstance(data, Mapping):
        raise SearchValidationError("query AST must be an object")
    migrated = migrate_ast(data)
    try:
        ast = QueryAST.model_validate(migrated)
    except ValidationError as exc:
        raise SearchValidationError(str(exc)) from exc
    return _validate_semantics(ast)


def _normalize_node(node: Node) -> Any:
    """Canonical node dict: sorted/deduped where order is not semantic."""
    if isinstance(node, Cond):
        value = node.value
        if node.field == "tags" and isinstance(value, (list, tuple)):
            value = sorted({str(v).strip() for v in value})
        elif node.field in {"folder", "type"} and isinstance(value, (list, tuple)):
            value = sorted({str(v) for v in value})
        elif node.field == "source_domain" and isinstance(value, str):
            value = value.strip().lower()
        elif node.field in {"keyword", "title", "name"} and isinstance(value, str):
            value = " ".join(value.split())
        elif (
            node.op == "last"
            and node.field in {"date_added", "date_taken"}
            and isinstance(value, Mapping)
        ):
            value = {"amount": value.get("amount"), "unit": value.get("unit")}
        return {"field": node.field, "op": node.op, "value": value}
    for key, children in (("all", node.all_), ("any", node.any_), ("none", node.none_)):
        if children is not None:
            normalized = [_normalize_node(c) for c in children]
            normalized.sort(key=lambda c: json.dumps(c, sort_keys=True, default=str))
            return {key: normalized}
    return {"all": []}  # unreachable: Group validator requires one key


def _normalize_children(nodes: Sequence[Node]) -> list[Any]:
    """Canonical child list: normalized, deduped, sorted by canonical JSON."""
    normalized = [_normalize_node(n) for n in nodes]
    seen: dict[str, Any] = {}
    for entry in normalized:
        seen[json.dumps(entry, sort_keys=True, default=str)] = entry
    return [seen[k] for k in sorted(seen)]


def normalize_query(query: Mapping[str, Any] | QueryAST) -> dict[str, Any]:
    """Query-key-friendly canonical AST dict (stable under cond/tag reordering)."""
    ast = parse_query(query)
    scope: dict[str, Any] = {"kind": ast.scope.kind}
    if ast.scope.kind == "subtree":
        scope["folder_id"] = ast.scope.folder_id
    return {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "scope": scope,
        "all": _normalize_children(ast.all_),
        "any": _normalize_children(ast.any_),
        "none": _normalize_children(ast.none_),
    }


def _assert_supported(ast: QueryAST) -> None:
    """Reject reserved fields anywhere in the tree (execution-time gate)."""

    def walk(node: Node) -> None:
        """Walk one node raising on the first reserved Cond."""
        if isinstance(node, Cond):
            if _is_reserved(node.field):
                raise UnsupportedFieldError(node.field)
            return
        for children in (node.all_, node.any_, node.none_):
            for child in children or []:
                walk(child)

    for children in (ast.all_, ast.any_, ast.none_):
        for node in children:
            walk(node)


def _resolve_tag_chain(conn: Connection, term: str) -> str:
    """Canonical tag name via taxonomy's alias-chain resolution (S4).

    Taxonomy owns the chain walk; search only translates its errors into
    SearchValidationError at this seam.
    """
    try:
        return resolve_tag_term_conn(conn, term.strip())
    except (AliasCycleError, TaxonomyError) as exc:
        raise SearchValidationError(str(exc)) from exc


def _resolve_tag_id(conn: Connection, term: str) -> str | None:
    """Canonical tag id via taxonomy's resolution (S4), or None."""
    if not isinstance(term, str) or not term.strip():
        return None
    try:
        return resolve_tag_id_conn(conn, term.strip())
    except (AliasCycleError, TaxonomyError) as exc:
        raise SearchValidationError(str(exc)) from exc


def _folder_exists(conn: Connection, folder_id: str) -> bool:
    """True when a Folder row exists."""
    return conn.execute(select(folders.c.id).where(folders.c.id == folder_id)).first() is not None


# Subtree walk: taxonomy.subtree_folder_ids (canonical CTE, S4) — imported above.


# --- Compiler --------------------------------------------------------------------


def _escape_like(value: str) -> str:
    """Escape LIKE wildcards in a substring pattern."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _host_expr_sql(value_sql: str) -> str:
    """SQL expression extracting a bare lowercase host from a URL-ish SQL value."""
    return (
        f"lower(split_part(regexp_replace(coalesce(substring({value_sql} from '://([^/]+)'), "
        f"{value_sql}, ''), '^.*@', ''), ':', 1))"
    )


class _Compiler:
    """AST -> SQLAlchemy clause list. One instance per query (param counter)."""

    def __init__(
        self, conn: Connection, *, now: datetime | None = None, trash: bool = False
    ) -> None:
        """Bind the compiler to a connection for alias/subtree resolution."""
        self._conn = conn
        self._now = _resolve_now(now)
        self._trash = trash
        self._n = 0

    def _param(self, value: Any) -> tuple[str, Any]:
        """Fresh bind-parameter name + value (avoids collisions across conds)."""
        self._n += 1
        return f"p{self._n}", value

    def compile(self, ast: QueryAST) -> Any:
        """Compile the whole AST: trash flag + scope + all/any/none."""
        clauses: list[Any] = [
            items.c.deleted_at.is_not(None) if self._trash else items.c.deleted_at.is_(None)
        ]
        scope_clause = self._scope_clause(ast.scope)
        if scope_clause is not None:
            clauses.append(scope_clause)
        for key, children in (("all", ast.all_), ("any", ast.any_), ("none", ast.none_)):
            clause = self._combine(key, children)
            if clause is not None:
                clauses.append(clause)
        return and_(*clauses)

    def _scope_clause(self, scope: Scope) -> Any:
        """Scope clause: library = trash-only; subtree = membership in the tree."""
        if scope.kind == "library":
            return None
        assert scope.folder_id is not None
        if not _folder_exists(self._conn, scope.folder_id):
            raise SearchNotFoundError(f"folder not found: {scope.folder_id}")
        ids = subtree_folder_ids(self._conn, scope.folder_id)
        if not ids:
            return false()
        subq = select(item_folders.c.item_id).where(item_folders.c.folder_id.in_(ids))
        return items.c.id.in_(subq)

    def _combine(self, kind: str, children: Sequence[Node]) -> Any:
        """Combine child clauses by all/any/none semantics (empty = no constraint)."""
        parts = [c for c in (self._node_clause(n) for n in children) if c is not None]
        if not parts:
            return None
        if kind == "all":
            return and_(*parts) if len(parts) > 1 else parts[0]
        combined = or_(*parts) if len(parts) > 1 else parts[0]
        return combined if kind == "any" else not_(combined)

    def _node_clause(self, node: Node) -> Any:
        """Clause for one Cond or Group node."""
        if isinstance(node, Cond):
            return self._cond_clause(node)
        for kind, children in (("all", node.all_), ("any", node.any_), ("none", node.none_)):
            if children is not None:
                return self._combine(kind, children)
        return None  # unreachable

    def _cond_clause(self, cond: Cond) -> Any:
        """Compile one leaf Cond to a SQLAlchemy/text clause."""
        field, op, value = cond.field, cond.op, cond.value
        if field == "keyword":
            return self._keyword_clause(str(value))
        if field == "title":
            return self._text_field(items.c.title, op, str(value))
        if field == "name":
            return self._text_field(items.c.submitted_filename, op, str(value))
        if field == "tags":
            return self._tags_clause(op, [str(v) for v in value])
        if field == "folder":
            return self._folder_clause(op, [str(v) for v in value])
        if field == "type":
            values = value if isinstance(value, list) else [value]
            clause = self._type_values_clause([str(v) for v in values])
            return not_(clause) if op == "is_not" else clause
        if field == "ext":
            values = value if isinstance(value, list) else [value]
            clause = items.c.ext.in_([str(v).lower().lstrip(".") for v in values])
            return not_(clause) if op == "is_not" else clause
        if field == "mime":
            values = value if isinstance(value, list) else [value]
            clause = items.c.mime.in_([str(v) for v in values])
            return not_(clause) if op == "is_not" else clause
        if field == "kind":
            values = value if isinstance(value, list) else [value]
            name, wanted = self._param(",".join(str(v) for v in values))
            clause = text(
                f"(items.media ->> 'kind') IN (SELECT unnest(string_to_array(:{name}, ',')))"
            ).bindparams(BindParameter(name, wanted))
            return not_(clause) if op == "is_not" else clause
        if field in {"dims_w", "dims_h", "size", "duration_ms", "rating"}:
            column = {
                "dims_w": items.c.width,
                "dims_h": items.c.height,
                "size": items.c.size_bytes,
                "duration_ms": items.c.duration_ms,
                "rating": items.c.rating,
            }[field]
            return self._numeric_clause(column, op, value)
        if field == "shape":
            return self._shape_clause(op, str(value).strip().lower())
        if field in {"date_added", "date_taken"}:
            column = items.c.imported_at if field == "date_added" else items.c.taken_at
            return self._date_clause(column, op, value)
        if field == "source_domain":
            return self._domain_clause(op, str(value).strip().lower())
        if field == "favorite":
            return items.c.favorite.is_(bool(value))
        if field in {"media", "exif"}:
            return self._media_clause(op, value, field=field)
        raise SearchValidationError(f"unknown search field: {field!r}")  # pragma: no cover

    def _text_field(self, column: Any, op: str, value: str) -> Any:
        """contains/equals/starts_with on a text column."""
        if op == "contains":
            return column.ilike(f"%{_escape_like(value)}%", escape="\\")
        if op == "starts_with":
            return column.ilike(f"{_escape_like(value)}%", escape="\\")
        return column == value

    def _keyword_clause(self, value: str) -> Any:
        """tsvector match OR trgm substring on title/filename/tags_text."""
        tokens = [t for t in re.split(r"\s+", value.strip()) if t]
        resolved: list[str] = []
        for token in tokens:
            try:
                resolved.append(_resolve_tag_chain(self._conn, token))
            except SearchValidationError:
                resolved.append(token)
        phrase = " ".join(resolved) or value.strip()
        pname, pvalue = self._param(phrase)
        parts: list[Any] = [
            text(f"items.search_tsv @@ plainto_tsquery('simple', :{pname})").bindparams(
                BindParameter(pname, pvalue)
            )
        ]
        for token in dict.fromkeys([*tokens, *resolved]):
            pat_name, pat = self._param(f"%{_escape_like(token)}%")
            bind = BindParameter(pat_name, pat)
            parts.append(
                or_(
                    text(f"items.title ILIKE :{pat_name} ESCAPE '\\'").bindparams(bind),
                    text(f"items.submitted_filename ILIKE :{pat_name} ESCAPE '\\'").bindparams(
                        bind
                    ),
                    text(f"items.tags_text ILIKE :{pat_name} ESCAPE '\\'").bindparams(bind),
                )
            )
        return or_(*parts) if len(parts) > 1 else parts[0]

    def _tags_clause(self, op: str, terms: list[str]) -> Any:
        """any/all/lacks over alias-resolved canonical tag ids (None = constrains nothing)."""
        resolved: list[str | None] = []
        seen: set[str] = set()
        for term in terms:
            tag_id = _resolve_tag_id(self._conn, term)
            if tag_id is not None and tag_id not in seen:
                seen.add(tag_id)
            resolved.append(tag_id)
        known = [t for t in resolved if t is not None]
        has_unknown = any(t is None for t in resolved)
        known_unique = sorted(set(known))
        if op == "lacks":
            if not known_unique:
                return None  # no known tag to lack: no constraint
            subq = select(item_tags_table.c.item_id).where(
                item_tags_table.c.tag_id.in_(known_unique)
            )
            return items.c.id.notin_(subq)
        if op == "any":
            if not known_unique:
                return false()
            subq = select(item_tags_table.c.item_id).where(
                item_tags_table.c.tag_id.in_(known_unique)
            )
            return items.c.id.in_(subq)
        if has_unknown or not known_unique:  # all
            return false()
        # Items carrying every known tag: GROUP BY/HAVING over the tag_id
        # index (a correlated per-row count degrades badly at scale).
        carrying_all = (
            select(item_tags_table.c.item_id)
            .where(item_tags_table.c.tag_id.in_(known_unique))
            .group_by(item_tags_table.c.item_id)
            .having(func.count(func.distinct(item_tags_table.c.tag_id)) == len(known_unique))
        )
        return items.c.id.in_(carrying_all)

    def _folder_clause(self, op: str, folder_ids: list[str]) -> Any:
        """Direct membership / subtree membership / direct not-membership."""
        if op == "in_subtree":
            ids: list[str] = []
            for fid in folder_ids:
                ids.extend(subtree_folder_ids(self._conn, fid))
            if not ids:
                return false()
            subq = select(item_folders.c.item_id).where(item_folders.c.folder_id.in_(ids))
            return items.c.id.in_(subq)
        subq = select(item_folders.c.item_id).where(item_folders.c.folder_id.in_(folder_ids))
        return items.c.id.notin_(subq) if op == "not_in" else items.c.id.in_(subq)

    def _type_values_clause(self, values: list[str]) -> Any:
        """OR of group/ext/mime interpretations of type values."""
        parts: list[Any] = []
        all_exts: set[str] = set().union(*TYPE_GROUPS.values())
        for raw in values:
            value = raw.strip().lower()
            if value == "other":
                parts.append(
                    and_(
                        items.c.ext.notin_(sorted(all_exts)),
                        not_(items.c.mime.like("image/%")),
                        not_(items.c.mime.like("video/%")),
                        not_(items.c.mime.like("audio/%")),
                    )
                )
            elif value in TYPE_GROUPS:
                prefix = {
                    "image": "image/",
                    "video": "video/",
                    "audio": "audio/",
                    "pdf": "application/pdf",
                }[value]
                mime_clause = (
                    items.c.mime.startswith(prefix)
                    if prefix.endswith("/")
                    else items.c.mime == prefix
                )
                parts.append(or_(items.c.ext.in_(sorted(TYPE_GROUPS[value])), mime_clause))
            elif "/" in value:
                parts.append(items.c.mime == value)
            else:
                parts.append(items.c.ext == value.lstrip("."))
        return or_(*parts) if len(parts) > 1 else parts[0]

    def _numeric_clause(self, column: Any, op: str, value: Any) -> Any:
        """eq/gt/gte/lt/lte/between against a numeric column."""
        if op == "between":
            lo, hi = value
            return and_(column >= lo, column <= hi)
        return {
            "eq": column == value,
            "gt": column > value,
            "gte": column >= value,
            "lt": column < value,
            "lte": column <= value,
        }[op]

    def _shape_clause(self, op: str, value: str) -> Any:
        """landscape w>h / portrait w<h / square w=h (null dims never match)."""
        clause = {
            "landscape": items.c.width > items.c.height,
            "portrait": items.c.width < items.c.height,
            "square": items.c.width == items.c.height,
        }[value]
        return not_(clause) if op == "is_not" else clause

    def _date_clause(self, column: Any, op: str, value: Any) -> Any:
        """Date comparisons; date-only bounds cover the whole day (documented)."""
        if op == "last":
            cutoff = _last_cutoff(value, "date", self._now)
            return and_(column >= cutoff, column <= self._now)
        if op == "between":
            lo, _ = _parse_date_value(value[0], "date")
            hi, hi_date_only = _parse_date_value(value[1], "date")
            if hi_date_only:
                return and_(column >= lo, column < hi + timedelta(days=1))
            return and_(column >= lo, column <= hi)
        moment, date_only = _parse_date_value(value, "date")
        if op == "gte":
            return column >= moment
        if op == "gt":
            return column > moment if not date_only else column >= moment + timedelta(days=1)
        if op == "lt":
            return column < moment
        if op == "lte":
            return column < moment + timedelta(days=1) if date_only else column <= moment
        if date_only:  # eq on a date-only value = that whole day
            return and_(column >= moment, column < moment + timedelta(days=1))
        return column == moment

    def _domain_clause(self, op: str, value: str) -> Any:
        """source_domain is/is_not/contains over provenance + source_url."""
        contains = op == "contains"
        name, wanted = self._param(f"%{value}%" if contains else value)
        comparator = "LIKE" if contains else "="
        origin_host = _host_expr_sql("p->>'origin_url'")
        source_host = _host_expr_sql("items.source_url")
        clause = text(
            "EXISTS (SELECT 1 FROM jsonb_array_elements(items.provenance) AS p "
            f"WHERE {origin_host} {comparator} :{name} "
            f"OR lower(coalesce(p->>'site', '')) {comparator} :{name}) "
            f"OR {source_host} {comparator} :{name}"
        ).bindparams(BindParameter(name, wanted))
        return not_(clause) if op == "is_not" else clause

    def _media_clause(self, op: str, value: Any, *, field: str = "media") -> Any:
        """media JSONB key equality: (media ->> key) =/: value (JSON scalars).

        The `exif` field reads one level down (`media.exif`, populated by
        the preview pipeline, P3): `{"key": "make", "value": "Canon"}`.
        """
        key = str(value["key"])
        raw = value.get("value")
        if isinstance(raw, bool):
            rendered = "true" if raw else "false"
        elif raw is None:
            rendered = ""
        elif isinstance(raw, (dict, list)):
            rendered = json.dumps(raw)
        else:
            rendered = str(raw)
        kname, kval = self._param(key)
        vname, vval = self._param(rendered)
        operator = "=" if op == "eq" else "IS DISTINCT FROM"
        target = "items.media -> 'exif' ->>" if field == "exif" else "items.media ->>"
        clause = text(f"({target} :{kname}) {operator} :{vname}")
        return clause.bindparams(BindParameter(kname, kval), BindParameter(vname, vval))


def _compile(
    conn: Connection, ast: QueryAST, *, now: datetime | None = None, trash: bool = False
) -> Any:
    """Compile a validated AST to one WHERE clause (the single search path)."""
    _assert_supported(ast)
    return _Compiler(conn, now=now, trash=trash).compile(ast)


# --- Search execution + keyset pagination ---------------------------------------


def _encode_cursor(sort: str, key: Any, item_id: str) -> str:
    """Opaque cursor: base64url JSON {sort, key, id} (key = ISO time or title)."""
    payload = {
        "sort": sort,
        "key": key.isoformat() if isinstance(key, datetime) else str(key),
        "id": item_id,
    }
    raw = json.dumps(payload, sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str, sort: str) -> tuple[Any, str]:
    """Decode + validate a cursor for the requested sort."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except Exception as exc:
        raise SearchValidationError("invalid cursor") from exc
    if not isinstance(payload, dict) or payload.get("sort") != sort:
        raise SearchValidationError("cursor was minted for a different sort")
    key, item_id = payload.get("key"), payload.get("id")
    if not isinstance(key, str) or not isinstance(item_id, str) or not item_id:
        raise SearchValidationError("invalid cursor")
    if sort.startswith("created"):
        try:
            moment = datetime.fromisoformat(key)
        except ValueError as exc:
            raise SearchValidationError("invalid cursor") from exc
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)), item_id
    return key, item_id


def _keyset_clause(sort: str, key: Any, item_id: str) -> Any:
    """Strictly-past-the-row clause for the (sort_key, id) ordering."""
    if sort == "created_desc":
        return or_(items.c.created_at < key, and_(items.c.created_at == key, items.c.id < item_id))
    if sort == "created_asc":
        return or_(items.c.created_at > key, and_(items.c.created_at == key, items.c.id > item_id))
    if sort == "title_asc":
        return or_(items.c.title > key, and_(items.c.title == key, items.c.id > item_id))
    return or_(items.c.title < key, and_(items.c.title == key, items.c.id < item_id))


def _order_by(sort: str) -> list[Any]:
    """ORDER BY for a sort name (ids break ties: ordering is total)."""
    if sort == "created_desc":
        return [desc(items.c.created_at), desc(items.c.id)]
    if sort == "created_asc":
        return [asc(items.c.created_at), asc(items.c.id)]
    if sort == "title_asc":
        return [asc(items.c.title), asc(items.c.id)]
    return [desc(items.c.title), desc(items.c.id)]


def _trash_order_by(sort: str) -> list[Any]:
    """ORDER BY for a trash sort name (deleted_at/title, id breaks ties)."""
    if sort == "deleted_desc":
        return [desc(items.c.deleted_at), desc(items.c.id)]
    if sort == "deleted_asc":
        return [asc(items.c.deleted_at), asc(items.c.id)]
    if sort == "title_asc":
        return [asc(items.c.title), asc(items.c.id)]
    return [desc(items.c.title), desc(items.c.id)]


def _tag_names_subquery() -> Any:
    """Correlated array of canonical tag names for one Item row."""
    return (
        select(func.array_agg(tags.c.name))
        .select_from(item_tags_table.join(tags, item_tags_table.c.tag_id == tags.c.id))
        .where(item_tags_table.c.item_id == items.c.id)
        .correlate(items)
        .scalar_subquery()
        .label("tag_names")
    )


def _page_stmt(clause: Any, *, sort: str, limit: int, cursor: str | None) -> Select[Any]:
    """Page select: items + aggregated tag names, keyset-filtered, limit+1."""
    stmt = (
        select(items, _tag_names_subquery())
        .where(clause)
        .order_by(*_order_by(sort))
        .limit(limit + 1)
    )
    if cursor:
        key, last_id = _decode_cursor(cursor, sort)
        stmt = stmt.where(_keyset_clause(sort, key, last_id))
    return stmt


def search_items(
    engine: Engine,
    query: Mapping[str, Any] | QueryAST,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    sort: str = "created_desc",
    now: datetime | None = None,
) -> SearchPage:
    """Execute a Query AST: cursor page (keyset) + total of the filtered set.

    `now` is the execution instant for relative-date (`last`) windows;
    None means real UTC now.
    """
    if sort not in SORTS:
        raise SearchValidationError(f"sort must be one of {SORTS}")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_LIMIT:
        raise SearchValidationError(f"limit must be an integer in 1..{MAX_LIMIT}")
    ast = parse_query(query)
    with engine.connect() as conn:
        clause = _compile(conn, ast, now=now)
        total = int(
            conn.execute(select(func.count()).select_from(items).where(clause)).scalar_one()
        )
        rows = [
            dict(r)
            for r in conn.execute(
                _page_stmt(clause, sort=sort, limit=limit, cursor=cursor)
            ).mappings()
        ]
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    for row in page_rows:
        row["tags"] = sorted(row.pop("tag_names") or [])
    next_cursor: str | None = None
    if has_more and page_rows:
        last = page_rows[-1]
        key_field = items.c.created_at if sort.startswith("created") else items.c.title
        next_cursor = _encode_cursor(sort, last[key_field.name], str(last["id"]))
    return SearchPage(items=page_rows, total=total, next_cursor=next_cursor)


def search_trash(
    engine: Engine,
    query: Mapping[str, Any] | QueryAST,
    *,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    sort: str = "deleted_desc",
    now: datetime | None = None,
) -> TrashPage:
    """Execute a Query AST over trashed Items only: offset page + filtered total.

    Trash-ness is a compiler flag, never an AST scope. Sorts are their own
    enum (`TRASH_SORTS`) and never touch the live cursor/keyset path.
    """
    if sort not in TRASH_SORTS:
        raise SearchValidationError(f"sort must be one of {TRASH_SORTS}")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_LIMIT:
        raise SearchValidationError(f"limit must be an integer in 1..{MAX_LIMIT}")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise SearchValidationError("offset must be a non-negative integer")
    ast = parse_query(query)
    with engine.connect() as conn:
        clause = _compile(conn, ast, now=now, trash=True)
        total = int(
            conn.execute(select(func.count()).select_from(items).where(clause)).scalar_one()
        )
        rows = [
            dict(r)
            for r in conn.execute(
                select(items, _tag_names_subquery())
                .where(clause)
                .order_by(*_trash_order_by(sort))
                .limit(limit)
                .offset(offset)
            ).mappings()
        ]
    for row in rows:
        row["tags"] = sorted(row.pop("tag_names") or [])
    return TrashPage(items=rows, total=total, limit=limit, offset=offset)


# --- Facets -----------------------------------------------------------------------


def _facet_rows(conn: Connection, sql: str, ids: list[str]) -> list[dict[str, Any]]:
    """Facet aggregation over an id set via one text query (ANY array bind)."""
    if not ids:
        return []
    stmt = text(sql).bindparams(BindParameter("ids", ids, type_=ARRAY(String)))
    return [dict(r) for r in conn.execute(stmt).mappings()]


def facet_counts(
    engine: Engine,
    query: Mapping[str, Any] | QueryAST,
    *,
    now: datetime | None = None,
    trash: bool = False,
) -> dict[str, Any]:
    """Facet counts over the exact filtered set of `query` (zero counts pruned).

    `trash=True` computes over trashed Items only; the live path is unchanged.

    Dimensions: total, tags (canonical names), types (ext-groups), extensions,
    shapes, favorite, folders (direct membership paths), source_domains
    (provenance origin_url/site + source_url hosts). Every returned count
    is > 0: values absent from the filtered set are omitted entirely.
    """
    ast = parse_query(query)
    with engine.connect() as conn:
        clause = _compile(conn, ast, now=now, trash=trash)
        ids = [str(v) for v in conn.execute(select(items.c.id).where(clause)).scalars()]
        total = len(ids)

        def rows_for(sql: str) -> list[dict[str, Any]]:
            """Facet rows for the filtered id set."""
            return _facet_rows(conn, sql, ids)

        tag_rows = rows_for(
            "SELECT t.name AS value, count(*)::int AS count FROM item_tags it "
            "JOIN tags t ON t.id = it.tag_id WHERE it.item_id = ANY(:ids) "
            "GROUP BY t.name ORDER BY count DESC, t.name"
        )
        image_exts = ", ".join(sorted(TYPE_GROUPS["image"]))
        video_exts = ", ".join(sorted(TYPE_GROUPS["video"]))
        audio_exts = ", ".join(sorted(TYPE_GROUPS["audio"]))
        type_case = (
            "CASE"
            f" WHEN ext IN (SELECT unnest(string_to_array('{image_exts}', ',')))"
            " OR mime LIKE 'image/%' THEN 'image'"
            f" WHEN ext IN (SELECT unnest(string_to_array('{video_exts}', ',')))"
            " OR mime LIKE 'video/%' THEN 'video'"
            f" WHEN ext IN (SELECT unnest(string_to_array('{audio_exts}', ',')))"
            " OR mime LIKE 'audio/%' THEN 'audio'"
            " WHEN ext = 'pdf' OR mime = 'application/pdf' THEN 'pdf'"
            " ELSE 'other' END"
        )
        type_rows = rows_for(
            f"SELECT {type_case} AS value, count(*)::int AS count FROM items "
            "WHERE id = ANY(:ids) GROUP BY 1 ORDER BY count DESC, value"
        )
        ext_rows = rows_for(
            "SELECT ext AS value, count(*)::int AS count FROM items "
            "WHERE id = ANY(:ids) AND ext <> '' GROUP BY ext ORDER BY count DESC, ext"
        )
        shape_rows = rows_for(
            "SELECT CASE WHEN width > height THEN 'landscape' "
            "WHEN width < height THEN 'portrait' WHEN width = height THEN 'square' END AS value, "
            "count(*)::int AS count FROM items WHERE id = ANY(:ids) AND width IS NOT NULL "
            "AND height IS NOT NULL GROUP BY 1 ORDER BY value"
        )
        favorite_rows = rows_for(
            "SELECT favorite AS value, count(*)::int AS count FROM items "
            "WHERE id = ANY(:ids) GROUP BY favorite ORDER BY favorite DESC"
        )
        folder_rows = rows_for(
            "SELECT f.path AS value, count(*)::int AS count FROM item_folders ifold "
            "JOIN folders f ON f.id = ifold.folder_id WHERE ifold.item_id = ANY(:ids) "
            "GROUP BY f.path ORDER BY count DESC, f.path"
        )
        origin_host = _host_expr_sql("p->>'origin_url'")
        source_host = _host_expr_sql("items.source_url")
        domain_rows = rows_for(
            "SELECT domain AS value, count(*)::int AS count FROM ("
            "SELECT DISTINCT items.id AS item_id, d AS domain FROM items "
            "JOIN LATERAL jsonb_array_elements(items.provenance) AS p ON true "
            f"CROSS JOIN LATERAL (VALUES ({origin_host}), "
            "(lower(coalesce(p->>'site','')))) AS v(d) "
            "WHERE items.id = ANY(:ids) AND d <> '' "
            f"UNION SELECT DISTINCT items.id, {source_host} FROM items "
            f"WHERE items.id = ANY(:ids) AND ({source_host}) <> ''"
            ") per_item GROUP BY domain ORDER BY count DESC, domain"
        )

    def shaped(rows_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep only positive counts (group-by already omits zeros; belt+braces)."""
        return [
            {"value": r["value"], "count": int(r["count"])}
            for r in rows_list
            if int(r["count"]) > 0
        ]

    return {
        "total": total,
        "tags": shaped(tag_rows),
        "types": shaped(type_rows),
        "extensions": shaped(ext_rows),
        "shapes": shaped(shape_rows),
        "favorite": shaped(favorite_rows),
        "folders": shaped(folder_rows),
        "source_domains": shaped(domain_rows),
    }


# --- SmartFolders -------------------------------------------------------------------


def _registry(library: Path) -> dict:
    """Load library.json via the canonical store loader (sections filled)."""
    return load_registry(Path(library))


def _smart_record(row: Mapping[str, Any]) -> SmartFolderRecord:
    """SmartFolderRecord from a DB row mapping."""
    return SmartFolderRecord(
        id=str(row["id"]),
        name=str(row["name"]),
        query=dict(row["query"]),
        cached_count=int(row["cached_count"]) if row.get("cached_count") is not None else None,
        count_refreshed_at=row.get("count_refreshed_at"),
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


def _is_count_stale(
    cached_count: int | None, count_refreshed_at: Any, live_count: int | None
) -> bool:
    """Derived staleness: never refreshed, uncountable, or live moved from cached.

    Deviation from the spec's TTL wording (#26): there is no write-on-GET
    TTL refresh. Staleness is computed on read from the live total, and the
    cached count moves only on explicit refresh (or creation).
    """
    return (
        count_refreshed_at is None
        or cached_count is None
        or live_count is None
        or live_count != cached_count
    )


def _live_count(
    engine: Engine, query: Mapping[str, Any] | QueryAST, *, now: datetime | None = None
) -> int | None:
    """Live total for a persisted AST (one count query), or None if unexecutable."""
    try:
        return search_items(engine, query, limit=1, now=now).total
    except SearchError:
        return None


def _with_live_count(
    engine: Engine, record: SmartFolderRecord, *, now: datetime | None = None
) -> SmartFolderRecord:
    """Attach the computed live count + derived staleness to a record (read-only)."""
    live = _live_count(engine, record.query, now=now)
    return replace(
        record,
        live_count=live,
        count_stale=_is_count_stale(record.cached_count, record.count_refreshed_at, live),
    )


def _fetch_smart_folder(conn: Connection, folder_id: str) -> dict:
    """SmartFolder row by id or SmartFolderNotFoundError."""
    row = (
        conn.execute(select(smart_folders).where(smart_folders.c.id == folder_id))
        .mappings()
        .first()
    )
    if row is None:
        raise SmartFolderNotFoundError(f"smart folder not found: {folder_id}")
    return dict(row)


def create_smart_folder(
    library: Path,
    engine: Engine,
    name: str,
    query: Mapping[str, Any] | QueryAST,
    *,
    now: datetime | None = None,
) -> SmartFolderRecord:
    """Persist a SmartFolder: library.json first (truth), DB projection second.

    The cached count is the live total at creation; reserved-field queries
    are refused before anything is persisted.
    """
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 512:
        raise SearchValidationError("smart folder name must be 1..512 characters")
    ast = parse_query(query)
    _assert_supported(ast)
    normalized = normalize_query(ast)
    moment = _resolve_now(now)
    page = search_items(engine, ast, limit=1, now=moment)
    record_id = new_ulid()
    now = moment

    def _create(registry: dict) -> None:
        """Append the SmartFolder entry to the registry (in-lock)."""
        registry["smart_folders"] = [
            s for s in registry["smart_folders"] if str(s.get("id")) != record_id
        ]
        registry["smart_folders"].append(
            {
                "id": record_id,
                "name": name.strip(),
                "query": normalized,
                "cached_count": page.total,
                "count_refreshed_at": now.isoformat(),
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }
        )

    mutate_registry(Path(library), _create)
    with engine.begin() as conn:
        conn.execute(
            insert(smart_folders).values(
                id=record_id,
                name=name.strip(),
                query=normalized,
                cached_count=page.total,
                count_refreshed_at=now,
            )
        )
        row = _fetch_smart_folder(conn, record_id)
    return replace(_smart_record(row), live_count=page.total, count_stale=False)


def get_smart_folder(
    engine: Engine, folder_id: str, *, now: datetime | None = None
) -> SmartFolderRecord:
    """SmartFolder by id (DB projection read; live/stale computed on read)."""
    with engine.connect() as conn:
        record = _smart_record(_fetch_smart_folder(conn, folder_id))
    return _with_live_count(engine, record, now=now)


def list_smart_folders(engine: Engine, *, now: datetime | None = None) -> list[SmartFolderRecord]:
    """All SmartFolders in creation order (DB projection reads, live counts on read)."""
    with engine.connect() as conn:
        rows = conn.execute(
            select(smart_folders).order_by(smart_folders.c.created_at, smart_folders.c.id)
        ).mappings()
        records = [_smart_record(dict(r)) for r in rows]
    return [_with_live_count(engine, r, now=now) for r in records]


def delete_smart_folder(library: Path, engine: Engine, folder_id: str) -> None:
    """Delete a SmartFolder from library.json truth and the projection."""
    with engine.connect() as conn:
        _fetch_smart_folder(conn, folder_id)

    def _drop(registry: dict) -> None:
        """Remove the SmartFolder entry from the registry (in-lock)."""
        registry["smart_folders"] = [
            s for s in registry["smart_folders"] if str(s.get("id")) != folder_id
        ]

    mutate_registry(Path(library), _drop)
    with engine.begin() as conn:
        conn.execute(smart_folders.delete().where(smart_folders.c.id == folder_id))


def run_smart_folder(
    engine: Engine,
    folder_id: str,
    *,
    limit: int = DEFAULT_LIMIT,
    cursor: str | None = None,
    sort: str = "created_desc",
    now: datetime | None = None,
) -> SearchPage:
    """Run a SmartFolder's persisted AST live. Pure read: writes nothing.

    The page total is the live count; the persisted cached count moves only
    on explicit `refresh_smart_folder` (or creation), never on run.
    """
    with engine.connect() as conn:
        row = _fetch_smart_folder(conn, folder_id)
    return search_items(engine, row["query"], limit=limit, cursor=cursor, sort=sort, now=now)


def _persist_refreshed_count(
    engine: Engine, folder_id: str, count: int, refreshed_at: datetime
) -> None:
    """DB projection write of a refreshed count (runs after the registry lands)."""
    with engine.begin() as conn:
        conn.execute(
            update(smart_folders)
            .where(smart_folders.c.id == folder_id)
            .values(cached_count=count, count_refreshed_at=refreshed_at, updated_at=refreshed_at)
        )


def refresh_smart_folder(
    library: Path, engine: Engine, folder_id: str, *, now: datetime | None = None
) -> SmartFolderRecord:
    """Explicitly refresh the cached count: registry first, DB projection second.

    The live total is computed BEFORE the registry lock is taken (the lock
    is never held across search execution), then persisted under the
    registry lock. A crash between the two writes leaves the registry
    ahead; `rebuild_index` converges the projection back to it.
    """
    with engine.connect() as conn:
        row = _fetch_smart_folder(conn, folder_id)
    refreshed_at = _resolve_now(now)
    live = search_items(engine, row["query"], limit=1, now=refreshed_at).total

    def _iso(value: object) -> object:
        """ISO-8601 for datetimes, passthrough otherwise."""
        return value.isoformat() if isinstance(value, datetime) else value

    def _refresh(registry: dict) -> None:
        """Update (or synthesize) the registry entry (in-lock)."""
        entries = registry.get("smart_folders") or []
        for entry in entries:
            if isinstance(entry, dict) and str(entry.get("id")) == folder_id:
                entry["cached_count"] = live
                entry["count_refreshed_at"] = refreshed_at.isoformat()
                entry["updated_at"] = refreshed_at.isoformat()
                return
        entries.append(
            {
                "id": folder_id,
                "name": str(row["name"]),
                "query": dict(row["query"]),
                "cached_count": live,
                "count_refreshed_at": refreshed_at.isoformat(),
                "created_at": _iso(row.get("created_at")),
                "updated_at": refreshed_at.isoformat(),
            }
        )
        registry["smart_folders"] = entries

    mutate_registry(Path(library), _refresh)
    _persist_refreshed_count(engine, folder_id, live, refreshed_at)
    with engine.connect() as conn:
        fresh = _fetch_smart_folder(conn, folder_id)
    return replace(_smart_record(fresh), live_count=live, count_stale=False)
