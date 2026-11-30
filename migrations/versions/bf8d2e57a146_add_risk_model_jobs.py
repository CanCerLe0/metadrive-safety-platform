"""Persist training inputs, model versions, and run provenance."""

import sqlalchemy as sa
from alembic import op


revision = "bf8d2e57a146"
down_revision = "7a9c3d14b002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("simulation_runs", sa.Column("source", sa.String(30), nullable=False,
                                                 server_default="generated"))
    op.add_column("simulation_runs", sa.Column("public_clip_id", sa.String(200)))
    op.create_table(
        "model_training_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("run_ids_json", sa.JSON(), nullable=False),
        sa.Column("frozen_scenario_ids_json", sa.JSON(), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("metrics_json", sa.JSON()),
        sa.Column("covered_patterns_json", sa.JSON()),
        sa.Column("artifact_path", sa.Text()),
        sa.Column("artifact_sha256", sa.String(64)),
        sa.Column("model_version", sa.String(36)),
        sa.Column("training_digest", sa.String(64)),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_model_training_jobs_status_created_at", "model_training_jobs",
                    ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("model_training_jobs")
    op.drop_column("simulation_runs", "public_clip_id")
    op.drop_column("simulation_runs", "source")
