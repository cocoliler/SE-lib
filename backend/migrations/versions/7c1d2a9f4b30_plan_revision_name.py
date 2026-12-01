"""plan revision name

Revision ID: 7c1d2a9f4b30
Revises: 505d7395507e
Create Date: 2026-12-01 10:12:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '7c1d2a9f4b30'
down_revision: Union[str, None] = '505d7395507e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('plan_revisions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('name', sa.String(length=80), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('plan_revisions', schema=None) as batch_op:
        batch_op.drop_column('name')
