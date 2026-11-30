"""Add a persistent run queue without rewriting existing evidence."""

import sqlalchemy as sa
from alembic import op

revision = "7a9c3d14b002"
down_revision = "64649ea8b3bb"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scenario_version_id", sa.Uuid(), sa.ForeignKey("scenario_versions.id"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("visualize", sa.Boolean(), nullable=False),
        sa.Column("stop_requested", sa.Boolean(), nullable=False),
        sa.Column("sim_time_s", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'stopped')",
                           name="run_job_status"),
    )
    op.create_index("ix_run_jobs_scenario_version_id", "run_jobs", ["scenario_version_id"])
    op.create_index("ix_run_jobs_status_created_at", "run_jobs", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("run_jobs")
