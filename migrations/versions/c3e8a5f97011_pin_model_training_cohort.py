"""Persist the explicit training cohort for each model job.

Legacy queued jobs receive an empty cohort and cannot silently train on all
archived runs after this migration.
"""

import sqlalchemy as sa
from alembic import op


revision = "c3e8a5f97011"
down_revision = "bf8d2e57a146"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_training_jobs", sa.Column(
        "training_run_ids_json", sa.JSON(), nullable=False, server_default=sa.text("'[]'"),
    ))
    op.add_column("model_training_jobs", sa.Column("coverage_rule_version", sa.String(100)))


def downgrade() -> None:
    op.drop_column("model_training_jobs", "coverage_rule_version")
    op.drop_column("model_training_jobs", "training_run_ids_json")
