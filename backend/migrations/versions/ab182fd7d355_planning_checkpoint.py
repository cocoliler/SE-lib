"""Persist resumable planning checkpoints."""

from alembic import op
import sqlalchemy as sa

revision = "ab182fd7d355"
down_revision = "7c1d2a9f4b30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("planning_runs") as table:
        table.add_column(sa.Column("checkpoint_key", sa.String(64), nullable=True))
        table.add_column(sa.Column("checkpoint_json", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("planning_runs") as table:
        table.drop_column("checkpoint_json")
        table.drop_column("checkpoint_key")
