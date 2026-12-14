"""review fixes: halfvec embeddings, board/share stubs, color histograms, Owner role drop

Revision ID: 0005_review_fixes
Revises: 0004_search_service

One chained migration for the review-findings schema work:
- P8: `embeddings.embedding` becomes `halfvec(512)` (the `vector(512)`
  stub column held no data; dropped and re-added, no cast).
- P9: v1 stub schemas only (no execution/endpoints): `boards`, `spots`
  (spotId-keyed identity, remembered state), `user_board_state`,
  `shares`, `share_guests`.
- P10: `item_color_histograms` sparse OKLab histogram storage.
- S2: drop the unused `users.role` generality (the `users` table is the
  single Owner; the ORM class is `Owner`).
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_review_fixes"
down_revision: str | None = "0004_search_service"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply halfvec conversion, stub schemas, histogram table, role drop."""
    # P8: halfvec(512) replaces the empty vector(512) stub column.
    op.execute("ALTER TABLE embeddings DROP COLUMN embedding")
    op.execute("ALTER TABLE embeddings ADD COLUMN embedding halfvec(512)")

    # P9: board/share schema stubs (tables only; no execution until those tickets).
    op.create_table(
        "boards",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "spots",
        sa.Column("id", sa.String(26), primary_key=True),  # spotId-keyed identity
        sa.Column(
            "board_id",
            sa.String(26),
            sa.ForeignKey("boards.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="SET NULL")),
        sa.Column("type", sa.String(16), nullable=False),  # image|note
        sa.Column("x", sa.Float(), nullable=False),
        sa.Column("y", sa.Float(), nullable=False),
        sa.Column("w", sa.Float(), nullable=False),
        sa.Column("h", sa.Float(), nullable=False),
        sa.Column("z", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("crop_x", sa.Float()),
        sa.Column("crop_y", sa.Float()),
        sa.Column("crop_w", sa.Float()),
        sa.Column("crop_h", sa.Float()),
        sa.Column("text", sa.Text()),
        sa.Column("remembered", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("type IN ('image', 'note')", name="ck_spots_type"),
    )
    op.create_index("ix_spots_board_id", "spots", ["board_id"])
    op.create_index("ix_spots_item_id", "spots", ["item_id"])
    op.create_table(
        "user_board_state",
        sa.Column(
            "board_id",
            sa.String(26),
            sa.ForeignKey("boards.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("camera", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("board_id", "user_id"),
    )
    op.create_table(
        "shares",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column("slug", sa.String(128), nullable=False, unique=True),
        sa.Column("target_kind", sa.String(16), nullable=False),  # item|folder|smart_folder|board
        sa.Column("item_ids", postgresql.JSONB()),  # frozen snapshot for item/folder/smart shares
        sa.Column("board_id", sa.String(26), sa.ForeignKey("boards.id", ondelete="SET NULL")),
        sa.Column("password_hash", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("allow_download", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("show_metadata", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "share_guests",
        sa.Column("id", sa.String(26), primary_key=True),
        sa.Column(
            "share_id",
            sa.String(26),
            sa.ForeignKey("shares.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("display_name", sa.String(256), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_share_guests_share_id", "share_guests", ["share_id"])

    # P10: sparse OKLab histogram per Item (bins JSONB; palette derived from top bins).
    op.create_table(
        "item_color_histograms",
        sa.Column(
            "item_id", sa.String(26), sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("bins", postgresql.JSONB(), nullable=False),
        sa.Column("palette", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("item_id"),
    )

    # S2: the users table is the single Owner; drop the role generality.
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.drop_column("users", "role")


def downgrade() -> None:
    """Reverse the review-fixes schema changes."""
    op.add_column(
        "users",
        sa.Column("role", sa.String(length=16), server_default="owner", nullable=False),
    )
    op.create_check_constraint("ck_users_role", "users", "role IN ('owner', 'user')")
    op.drop_table("item_color_histograms")
    op.drop_index("ix_share_guests_share_id", table_name="share_guests")
    op.drop_table("share_guests")
    op.drop_table("shares")
    op.drop_table("user_board_state")
    op.drop_index("ix_spots_item_id", table_name="spots")
    op.drop_index("ix_spots_board_id", table_name="spots")
    op.drop_table("spots")
    op.drop_table("boards")
    op.execute("ALTER TABLE embeddings DROP COLUMN embedding")
    op.execute("ALTER TABLE embeddings ADD COLUMN embedding vector(512)")
