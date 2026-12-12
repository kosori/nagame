"""search service: items.search_tsv/tags_text, trgm/GIN indexes, smart_folders

Revision ID: 0004_search_service
Revises: 0004_jobs_lanes (chained at #9 merge into integration; originally 0003)

`search_tsv` is generated from Title/submitted filename plus `tags_text`,
a denormalized column maintained by triggers on item_tags (canonical tag
names only: aliases never appear in the tsv, alias resolution happens at
query time). OCR text lives in the separate `item_text` table and is
never mixed into this tsvector.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_search_service"
down_revision: str | None = "0004_jobs_lanes"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add keyword-search columns/indexes and the smart_folders table."""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.add_column("items", sa.Column("tags_text", sa.Text(), nullable=False, server_default=""))
    op.execute(
        "UPDATE items i SET tags_text = COALESCE("
        "(SELECT string_agg(t.name, ' ' ORDER BY t.name) FROM item_tags it "
        "JOIN tags t ON t.id = it.tag_id WHERE it.item_id = i.id), '')"
    )
    op.execute(
        "ALTER TABLE items ADD COLUMN search_tsv TSVECTOR GENERATED ALWAYS AS ("
        "setweight(to_tsvector('simple', coalesce(title, '')), 'A') || "
        "setweight(to_tsvector('simple', coalesce(submitted_filename, '')), 'B') || "
        "setweight(to_tsvector('simple', coalesce(tags_text, '')), 'B')"
        ") STORED"
    )
    op.execute("CREATE INDEX ix_items_search_tsv ON items USING GIN (search_tsv)")
    op.execute("CREATE INDEX ix_items_title_trgm ON items USING GIN (title gin_trgm_ops)")
    op.execute(
        "CREATE INDEX ix_items_submitted_filename_trgm "
        "ON items USING GIN (submitted_filename gin_trgm_ops)"
    )
    op.execute("CREATE INDEX ix_items_tags_text_trgm ON items USING GIN (tags_text gin_trgm_ops)")
    op.execute("CREATE INDEX ix_items_created_id ON items (created_at, id)")
    op.execute("CREATE INDEX ix_item_tags_tag_id ON item_tags (tag_id)")
    op.execute("CREATE INDEX ix_item_folders_folder_id ON item_folders (folder_id)")
    op.execute(
        "CREATE OR REPLACE FUNCTION nagame_sync_item_tags_text() RETURNS trigger AS $fn$ "
        "DECLARE target_item text := COALESCE(NEW.item_id, OLD.item_id); BEGIN "
        "UPDATE items SET tags_text = COALESCE("
        "(SELECT string_agg(t.name, ' ' ORDER BY t.name) FROM item_tags it "
        "JOIN tags t ON t.id = it.tag_id WHERE it.item_id = target_item), '') "
        "WHERE id = target_item; RETURN NULL; END $fn$ LANGUAGE plpgsql"
    )
    op.execute(
        "CREATE TRIGGER trg_item_tags_sync_tags_text "
        "AFTER INSERT OR UPDATE OR DELETE ON item_tags "
        "FOR EACH ROW EXECUTE FUNCTION nagame_sync_item_tags_text()"
    )
    op.execute(
        "CREATE OR REPLACE FUNCTION nagame_sync_tag_name_tags_text() RETURNS trigger AS $fn$ "
        "BEGIN "
        "UPDATE items SET tags_text = COALESCE("
        "(SELECT string_agg(t.name, ' ' ORDER BY t.name) FROM item_tags it "
        "JOIN tags t ON t.id = it.tag_id WHERE it.item_id = items.id), '') "
        "WHERE id IN (SELECT item_id FROM item_tags WHERE tag_id = NEW.id); "
        "RETURN NULL; END $fn$ LANGUAGE plpgsql"
    )
    op.execute(
        "CREATE TRIGGER trg_tags_sync_tags_text "
        "AFTER UPDATE OF name ON tags "
        "FOR EACH ROW EXECUTE FUNCTION nagame_sync_tag_name_tags_text()"
    )
    op.create_table(
        "smart_folders",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column("query", postgresql.JSONB(), nullable=False),
        sa.Column("cached_count", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    """Drop search columns/indexes/triggers and smart_folders."""
    op.drop_table("smart_folders")
    op.execute("DROP TRIGGER IF EXISTS trg_tags_sync_tags_text ON tags")
    op.execute("DROP TRIGGER IF EXISTS trg_item_tags_sync_tags_text ON item_tags")
    op.execute("DROP FUNCTION IF EXISTS nagame_sync_tag_name_tags_text()")
    op.execute("DROP FUNCTION IF EXISTS nagame_sync_item_tags_text()")
    op.drop_index("ix_item_folders_folder_id", table_name="item_folders")
    op.drop_index("ix_item_tags_tag_id", table_name="item_tags")
    op.drop_index("ix_items_created_id", table_name="items")
    op.drop_index("ix_items_tags_text_trgm", table_name="items")
    op.drop_index("ix_items_submitted_filename_trgm", table_name="items")
    op.drop_index("ix_items_title_trgm", table_name="items")
    op.drop_index("ix_items_search_tsv", table_name="items")
    op.drop_column("items", "search_tsv")
    op.drop_column("items", "tags_text")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
