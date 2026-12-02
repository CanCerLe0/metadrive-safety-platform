"""Persist equal-budget experiment requests and reports."""

import sqlalchemy as sa
from alembic import op


revision = "e8f5b1c90a62"
down_revision = "c3e8a5f97011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "experiment_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("model_job_id", sa.Uuid(), sa.ForeignKey("model_training_jobs.id"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("report_json", sa.JSON()),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_experiment_jobs_status_created_at", "experiment_jobs", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("experiment_jobs")
