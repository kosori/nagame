"""meta integrity: items.meta_seq + smart_folders.count_refreshed_at

Revision ID: 0006_meta_seq_counts
Revises: 0005_review_fixes

- `items.meta_seq`: per-Item meta.json sequence (BIGINT, default 0). Bumped
  at the meta-first write choke point; the DB projection carries the same
  value so verify/repair can tell meta-ahead (crash window) from DB-ahead
  and equal-seq divergence. Missing seq in legacy meta.json reads 0.
- `smart_folders.count_refreshed_at`: when cached_count was last refreshed
  (plumbing here; refresh behavior owned by the SmartFolder counts ticket).
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0006_meta_seq_counts"
down_revision: str | None = "0005_review_fixes"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add items.meta_seq and smart_folders.count_refreshed_at."""
    op.add_column(
        "items", sa.Column("meta_seq", sa.BigInteger(), nullable=False, server_default="0")
    )
    op.add_column("smart_folders", sa.Column("count_refreshed_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    """Drop items.meta_seq and smart_folders.count_refreshed_at."""
    op.drop_column("smart_folders", "count_refreshed_at")
    op.drop_column("items", "meta_seq")
