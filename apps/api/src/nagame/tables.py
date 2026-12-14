"""Core table definitions for the ingest projection (mirrors migration 0002).

Postgres is an expendable projection: these tables are rebuilt from
`library.json` + per-Item `meta.json` by `rebuild-index`. Embeddings and
item_text are schema stubs until the AI tickets; their on-disk sidecars
under `ai/` remain truth and are never recomputed by rebuild.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.types import UserDefinedType


class HalfVec512(UserDefinedType):
    """pgvector `halfvec(512)` (raw SQL type; no pgvector python dependency)."""

    def get_col_spec(self, **kw: object) -> str:
        """DDL column spec for the halfvec type."""
        return "halfvec(512)"


metadata = MetaData()

items = Table(
    "items",
    metadata,
    Column("id", String(26), primary_key=True),  # ULID, allocated after SHA-256 miss
    Column("sha256", String(64), nullable=False, unique=True, index=True),
    Column("ext", String(32), nullable=False),
    Column("mime", String(128), nullable=False),
    Column("size_bytes", BigInteger, nullable=False),
    Column("title", String(512), nullable=False),
    Column("submitted_filename", String(512), nullable=False),
    Column("filename_mismatch", Boolean, nullable=False, server_default="false"),
    Column("width", Integer),
    Column("height", Integer),
    Column("duration_ms", Integer),
    Column("favorite", Boolean, nullable=False, server_default="false"),
    Column("rating", Integer),
    Column("source_url", Text),
    Column("notes", Text),
    Column("provenance", JSONB, nullable=False, server_default="[]"),
    Column("media", JSONB, nullable=False, server_default="{}"),
    Column("preview_status", String(16), nullable=False, server_default="pending"),
    Column("thumbhash", Text),
    Column("folder_ids", JSONB, nullable=False, server_default="[]"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("taken_at", DateTime(timezone=True)),
    Column("deleted_at", DateTime(timezone=True)),
    Column("stack_id", String(26)),
    Column("meta_seq", BigInteger, nullable=False, server_default="0"),
)

folders = Table(
    "folders",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("parent_id", String(26), ForeignKey("folders.id", ondelete="SET NULL")),
    Column("name", String(512), nullable=False),
    Column("path", String(2048), nullable=False, unique=True),  # case-sensitive rel path
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

item_folders = Table(
    "item_folders",
    metadata,
    Column("item_id", String(26), ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
    Column("folder_id", String(26), ForeignKey("folders.id", ondelete="CASCADE"), nullable=False),
    PrimaryKeyConstraint("item_id", "folder_id"),
)

tags = Table(
    "tags",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("name", String(256), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

tag_aliases = Table(
    "tag_aliases",
    metadata,
    Column("alias", String(256), primary_key=True),
    Column(
        "canonical_tag_id", String(26), ForeignKey("tags.id", ondelete="CASCADE"), nullable=False
    ),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

tag_groups = Table(
    "tag_groups",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("name", String(256), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

tag_group_members = Table(
    "tag_group_members",
    metadata,
    Column("group_id", String(26), ForeignKey("tag_groups.id", ondelete="CASCADE"), nullable=False),
    Column("tag_id", String(26), ForeignKey("tags.id", ondelete="CASCADE"), nullable=False),
    PrimaryKeyConstraint("group_id", "tag_id"),
)

item_tags = Table(
    "item_tags",
    metadata,
    Column("item_id", String(26), ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
    Column("tag_id", String(26), ForeignKey("tags.id", ondelete="CASCADE"), nullable=False),
    Column(
        "source", String(32), nullable=False, server_default="user"
    ),  # user|import|ai_suggestion
    Column("actor", String(128)),
    Column("term_at_write", String(256), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("item_id", "tag_id"),
)

jobs = Table(
    "jobs",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("kind", String(64), nullable=False),
    Column("lane", String(32), nullable=False, server_default="light"),
    Column("item_id", String(26), ForeignKey("items.id", ondelete="SET NULL")),
    Column("payload", JSONB, nullable=False, server_default="{}"),
    Column("state", String(16), nullable=False, server_default="queued"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("lease_until", DateTime(timezone=True)),
    Column("lease_owner", String(128)),
    Column("run_after", DateTime(timezone=True)),
    Column("last_error", Text),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# Migration 0007: at most one immediate queued/running trash_purge job.
Index(
    "uq_jobs_one_pending_trash_purge",
    jobs.c.kind,
    unique=True,
    postgresql_where=text(
        "kind = 'trash_purge' AND state IN ('queued', 'running') AND run_after IS NULL"
    ),
)

lane_controls = Table(
    "lane_controls",
    metadata,
    Column("lane", String(16), primary_key=True),
    Column("paused", Boolean, nullable=False, server_default="false"),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

events = Table(
    "events",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("actor", String(128)),
    Column("action", String(128), nullable=False),
    Column("item_id", String(26)),
    Column("batch_id", String(64)),
    Column("payload", JSONB, nullable=False, server_default="{}"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

models = Table(
    "models",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("name", String(256), nullable=False),
    Column("revision", String(256), nullable=False),
    Column("sha256", String(64)),
    Column("dim", Integer),
    Column("active", Boolean, nullable=False, server_default="false"),
    UniqueConstraint("name", "revision"),
)

item_ai_state = Table(
    "item_ai_state",
    metadata,
    Column("item_id", String(26), ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("status", String(16), nullable=False, server_default="pending"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("model_rev", String(256)),
    Column("reason", Text),
    PrimaryKeyConstraint("item_id", "kind"),
)

# Schema stubs (tables now, no execution until AI tickets): the migration
# defines `halfvec(512)` (P8); item_text mirrors the future OCR/PDF lane.
embeddings = Table(
    "embeddings",
    metadata,
    Column("item_id", String(26), ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
    Column("model_id", String(26), ForeignKey("models.id", ondelete="CASCADE"), nullable=False),
    Column("embedding", HalfVec512),
    PrimaryKeyConstraint("item_id", "model_id"),
)

# Board/Share schema stubs (P9: tables only, no execution/endpoints yet).
boards = Table(
    "boards",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("name", String(512), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

spots = Table(
    "spots",
    metadata,
    Column("id", String(26), primary_key=True),  # spotId-keyed identity
    Column("board_id", String(26), ForeignKey("boards.id", ondelete="CASCADE"), nullable=False),
    Column("item_id", String(26), ForeignKey("items.id", ondelete="SET NULL")),
    Column("type", String(16), nullable=False),  # image|note
    Column("x", Float, nullable=False),
    Column("y", Float, nullable=False),
    Column("w", Float, nullable=False),
    Column("h", Float, nullable=False),
    Column("z", Integer, nullable=False, server_default="0"),
    Column("crop_x", Float),
    Column("crop_y", Float),
    Column("crop_w", Float),
    Column("crop_h", Float),
    Column("text", Text),
    Column("remembered", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

user_board_state = Table(
    "user_board_state",
    metadata,
    Column("board_id", String(26), ForeignKey("boards.id", ondelete="CASCADE"), nullable=False),
    Column(
        "user_id", UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    ),
    Column("camera", JSONB, nullable=False, server_default="{}"),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("board_id", "user_id"),
)

shares = Table(
    "shares",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("slug", String(128), nullable=False, unique=True),
    Column("target_kind", String(16), nullable=False),  # item|folder|smart_folder|board
    Column("item_ids", JSONB),  # frozen snapshot for item/folder/smart shares
    Column("board_id", String(26), ForeignKey("boards.id", ondelete="SET NULL")),
    Column("password_hash", Text),
    Column("expires_at", DateTime(timezone=True)),
    Column("allow_download", Boolean, nullable=False, server_default="false"),
    Column("show_metadata", Boolean, nullable=False, server_default="true"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

share_guests = Table(
    "share_guests",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("share_id", String(26), ForeignKey("shares.id", ondelete="CASCADE"), nullable=False),
    Column("display_name", String(256), nullable=False),
    Column("token_hash", String(64), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

item_color_histograms = Table(
    "item_color_histograms",
    metadata,
    Column("item_id", String(26), ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
    Column("bins", JSONB, nullable=False),
    Column("palette", JSONB, nullable=False, server_default="[]"),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("item_id"),
)

smart_folders = Table(
    "smart_folders",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("name", String(512), nullable=False),
    Column("query", JSONB, nullable=False),  # canonical QueryAST (schema_version 1)
    Column("cached_count", Integer),
    Column("count_refreshed_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

item_text = Table(
    "item_text",
    metadata,
    Column("id", String(26), primary_key=True),
    Column("item_id", String(26), ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
    Column("kind", String(16), nullable=False),  # ocr|pdf|caption
    Column("body", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("item_id", "kind"),
)
