"""execution handoffs

Revision ID: c5d7e9f1a2b3
Revises: 9b2c4d6e8f01
Create Date: 2026-12-05 18:40:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5d7e9f1a2b3'
down_revision: Union[str, None] = '9b2c4d6e8f01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'execution_handoffs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('version_id', sa.String(length=36), nullable=False),
        sa.Column('workflow_id', sa.String(length=36), nullable=False),
        sa.Column('input_hash', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=True),
        sa.Column('reason', sa.String(length=120), nullable=True),
        sa.Column('request_json', sa.Text(), nullable=False),
        sa.Column('created_at', sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(['version_id'], ['workflow_versions.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('version_id', 'input_hash', name='uq_execution_handoff_input'),
    )
    op.create_index(
        'ix_execution_handoffs_version_created',
        'execution_handoffs', ['version_id', 'created_at'], unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_execution_handoffs_version_created', table_name='execution_handoffs')
    op.drop_table('execution_handoffs')
