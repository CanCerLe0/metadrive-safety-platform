"""pin trajectory evidence digest

Revision ID: 64649ea8b3bb
Revises: 9d18b478823b
"""
from alembic import op
import sqlalchemy as sa


revision = '64649ea8b3bb'
down_revision = '9d18b478823b'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Historical runs have no trusted digest; keep NULL so reads reject them
    # until they are re-run. Native ALTER preserves referenced rows/triggers.
    op.add_column('simulation_runs', sa.Column('trajectory_sha256', sa.String(length=64), nullable=True))


def downgrade() -> None:
    # SQLite >=3.35 supports DROP COLUMN without rebuilding the referenced
    # table, so child FKs and immutability triggers remain intact.
    op.execute('ALTER TABLE simulation_runs DROP COLUMN trajectory_sha256')
