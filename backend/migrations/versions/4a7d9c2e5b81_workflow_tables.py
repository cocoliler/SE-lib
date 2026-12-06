"""workflow tables

Revision ID: 4a7d9c2e5b81
Revises: 7c1d2a9f4b30
Create Date: 2026-12-05 10:00:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '4a7d9c2e5b81'
down_revision: Union[str, None] = '7c1d2a9f4b30'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'workflows',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('project_id', sa.String(length=36), nullable=False),
        sa.Column('spec_revision_id', sa.String(length=36), nullable=True),
        sa.Column('plan_revision_id', sa.String(length=36), nullable=True),
        sa.Column('workflow_type', sa.String(length=40), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=True),
        sa.Column('definition_json', sa.Text(), nullable=False),
        sa.Column('validation_json', sa.Text(), nullable=False),
        sa.Column('requirement_ids_json', sa.Text(), nullable=False),
        sa.Column('input_hash', sa.String(length=64), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.String(length=40), nullable=False),
        sa.Column('updated_at', sa.String(length=40), nullable=False),
        sa.CheckConstraint(
            "workflow_type IN ('software_development','application_runtime')",
            name='ck_workflow_type',
        ),
        sa.ForeignKeyConstraint(['project_id'], ['projects.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['spec_revision_id'], ['spec_revisions.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['plan_revision_id'], ['plan_revisions.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_workflows_project_created', 'workflows', ['project_id', 'created_at'])

    op.create_table(
        'workflow_versions',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('workflow_id', sa.String(length=36), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=80), nullable=True),
        sa.Column('definition_json', sa.Text(), nullable=False),
        sa.Column('validation_json', sa.Text(), nullable=False),
        sa.Column('input_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.String(length=40), nullable=False),
        sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('workflow_id', 'revision', name='uq_workflow_version'),
    )
    op.create_index(
        'ix_workflow_versions_workflow_created',
        'workflow_versions',
        ['workflow_id', 'created_at'],
    )


def downgrade() -> None:
    op.drop_index('ix_workflow_versions_workflow_created', table_name='workflow_versions')
    op.drop_table('workflow_versions')
    op.drop_index('ix_workflows_project_created', table_name='workflows')
    op.drop_table('workflows')
