"""ingest core: items/folders/tags/jobs/events projection + AI schema stubs

Revision ID: 0002_ingest_core
Revises: 0001

Merger note: slug revision chains on 0001; a parallel ticket also adds a
migration, so renumber/chain at merge time as needed.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_ingest_core"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ingest projection tables (no data; library FS is truth)."""
    op.create_table(
        "items",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("ext", sa.String(32), nullable=False),
        sa.Column("mime", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("submitted_filename", sa.String(512), nullable=False),
        sa.Column("filename_mismatch", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("favorite", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("rating", sa.Integer()),
        sa.Column("source_url", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.Column("provenance", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("media", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("preview_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("thumbhash", sa.Text()),
        sa.Column("folder_ids", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "imported_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("taken_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("stack_id", sa.String(26)),
    )
    op.create_index("ix_items_sha256", "items", ["sha256"])
    op.create_table(
        "folders",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column(
            "parent_id",
            sa.String(26),
            sa.ForeignKey("folders.id", ondelete="SET NULL"),
        ),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column("path", sa.String(2048), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "item_folders",
        sa.Column(
            "item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "folder_id",
            sa.String(26),
            sa.ForeignKey("folders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("item_id", "folder_id"),
    )
    op.create_table(
        "tags",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "tag_aliases",
        sa.Column("alias", sa.String(256), primary_key=True),
        sa.Column(
            "canonical_tag_id",
            sa.String(26),
            sa.ForeignKey("tags.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "tag_groups",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "tag_group_members",
        sa.Column(
            "group_id",
            sa.String(26),
            sa.ForeignKey("tag_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tag_id", sa.String(26), sa.ForeignKey("tags.id", ondelete="CASCADE"), nullable=False
        ),
        sa.PrimaryKeyConstraint("group_id", "tag_id"),
    )
    op.create_table(
        "item_tags",
        sa.Column(
            "item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "tag_id", sa.String(26), sa.ForeignKey("tags.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("source", sa.String(32), nullable=False, server_default="user"),
        sa.Column("actor", sa.String(128)),
        sa.Column("term_at_write", sa.String(256), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("item_id", "tag_id"),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("lane", sa.String(32), nullable=False, server_default="light"),
        sa.Column("item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="SET NULL")),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("actor", sa.String(128)),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("item_id", sa.String(26)),
        sa.Column("batch_id", sa.String(64)),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "models",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("revision", sa.String(256), nullable=False),
        sa.Column("sha256", sa.String(64)),
        sa.Column("dim", sa.Integer()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="false"),
        sa.UniqueConstraint("name", "revision"),
    )
    op.create_table(
        "item_ai_state",
        sa.Column(
            "item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("model_rev", sa.String(256)),
        sa.Column("reason", sa.Text()),
        sa.PrimaryKeyConstraint("item_id", "kind"),
    )
    op.create_table(
        "item_text",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column(
            "item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("item_id", "kind"),
    )
    # pgvector stub: vector column via raw SQL (no execution until AI tickets).
    op.execute(
        "CREATE TABLE embeddings ("
        " item_id VARCHAR(26) NOT NULL REFERENCES items(id) ON DELETE CASCADE,"
        " model_id VARCHAR(26) NOT NULL REFERENCES models(id) ON DELETE CASCADE,"
        " embedding vector(512),"
        " PRIMARY KEY (item_id, model_id))"
    )


def downgrade() -> None:
    """Drop ingest tables in reverse dependency order."""
    for table in (
        "embeddings",
        "item_text",
        "item_ai_state",
        "models",
        "events",
        "jobs",
        "item_tags",
        "tag_group_members",
        "tag_groups",
        "tag_aliases",
        "tags",
        "item_folders",
        "folders",
        "items",
    ):
        op.drop_table(table)
