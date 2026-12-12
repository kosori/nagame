"""jobs lanes: lease owner, run_after backoff, lane_controls pause flags

Revision ID: 0004_jobs_lanes
Revises: 0003_owner_auth
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0004_jobs_lanes"
down_revision: str | None = "0003_owner_auth"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add claim/lease columns, lane pause flags, and the queued-claim index."""
    op.add_column("jobs", sa.Column("lease_owner", sa.String(128), nullable=True))
    op.add_column("jobs", sa.Column("run_after", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "lane_controls",
        sa.Column("lane", sa.String(16), nullable=False),
        sa.Column("paused", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("lane"),
    )
    # Partial index matching the claim predicate (queued, lane, oldest first).
    op.create_index(
        "ix_jobs_claim",
        "jobs",
        ["lane", "created_at", "id"],
        postgresql_where=sa.text("state = 'queued'"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_claim", table_name="jobs")
    op.drop_table("lane_controls")
    op.drop_column("jobs", "run_after")
    op.drop_column("jobs", "lease_owner")
