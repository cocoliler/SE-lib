"""planning scope and module snapshots

模块契约不建独立表：任务只保存可选 module_id，快照列仅供导出包读取。

Revision ID: 9d3f5c7a2b10
Revises: 7c1d2a9f4b30
Create Date: 2026-12-02 09:40:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9d3f5c7a2b10'
down_revision: Union[str, None] = '7c1d2a9f4b30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('planning_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('scope', sa.String(length=10), nullable=False, server_default='FULL'))
        batch_op.add_column(sa.Column('modules_json', sa.Text(), nullable=True))
    with op.batch_alter_table('plan_revisions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('modules_json', sa.Text(), nullable=True))
    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('module_id', sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.drop_column('module_id')
    with op.batch_alter_table('plan_revisions', schema=None) as batch_op:
        batch_op.drop_column('modules_json')
    with op.batch_alter_table('planning_runs', schema=None) as batch_op:
        batch_op.drop_column('modules_json')
        batch_op.drop_column('scope')
