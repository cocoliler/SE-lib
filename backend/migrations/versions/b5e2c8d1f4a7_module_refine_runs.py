"""module refine runs

细化运行需要保存目标与提交草稿快照，并把合并差异落在运行行内。
计划版本仍然是扁平任务，不新增模块表。

Revision ID: b5e2c8d1f4a7
Revises: 9d3f5c7a2b10
Create Date: 2026-12-03 10:20:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b5e2c8d1f4a7'
down_revision: Union[str, None] = '9d3f5c7a2b10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('planning_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('target_module_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('target_task_id', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('base_json', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('base_hash', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('refine_json', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('planning_runs', schema=None) as batch_op:
        batch_op.drop_column('refine_json')
        batch_op.drop_column('base_hash')
        batch_op.drop_column('base_json')
        batch_op.drop_column('target_task_id')
        batch_op.drop_column('target_module_id')
