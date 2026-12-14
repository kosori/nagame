"""one pending trash_purge job: partial unique index (dedupe race guard)

Revision ID: 0007_purge_dedupe
Revises: 0006_meta_seq_counts

At most one immediate (run_after IS NULL) queued/running trash_purge job
may exist, so concurrent workers racing `ensure_daily_purge_job` cannot
double-enqueue the daily purge. Deferred successors (run_after = +24h,
enqueued by the purge handler while its own job is still running) are
deliberately outside the predicate: they must coexist with the running
job that spawns them, and the pending-job query still dedupes against
them. The loser of an insert race maps to the winner in
`ensure_daily_purge_job` (IntegrityError -> already-pending).
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0007_purge_dedupe"
down_revision: str | None = "0006_meta_seq_counts"
branch_labels: str | None = None
depends_on: str | None = None

PREDICATE = "kind = 'trash_purge' AND state IN ('queued', 'running') AND run_after IS NULL"


def upgrade() -> None:
    """Create the partial unique index on pending immediate purge jobs."""
    op.create_index(
        "uq_jobs_one_pending_trash_purge",
        "jobs",
        ["kind"],
        unique=True,
        postgresql_where=sa.text(PREDICATE),
    )


def downgrade() -> None:
    """Drop the partial unique index."""
    op.drop_index("uq_jobs_one_pending_trash_purge", table_name="jobs")
