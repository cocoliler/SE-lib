"""workflow layout

Revision ID: 9b2c4d6e8f01
Revises: 4a7d9c2e5b81
Create Date: 2026-12-05 17:10:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9b2c4d6e8f01'
down_revision: Union[str, None] = '4a7d9c2e5b81'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'workflow_layouts',
        sa.Column('workflow_id', sa.String(length=36), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('positions_json', sa.Text(), nullable=False),
        sa.Column('viewport_json', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('workflow_id'),
    )


def downgrade() -> None:
    op.drop_table('workflow_layouts')
