"""add rejected run status

Revision ID: a1b2c3d4e5f6
Revises: 0a4777baa645
Create Date: 2025-01-01 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = ('0a4777baa645', 'b901084e0a8b')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('incident_runs', 'status',
               existing_type=sa.Enum('RUNNING', 'WAITING_APPROVAL', 'APPROVED', 'EXECUTING', 'EXECUTED', 'STOPPED', 'COMPLETED', 'FAILED', name='runstatus'),
               type_=sa.Enum('RUNNING', 'WAITING_APPROVAL', 'APPROVED', 'EXECUTING', 'EXECUTED', 'STOPPED', 'COMPLETED', 'REJECTED', 'FAILED', name='runstatus'),
               existing_nullable=False)


def downgrade() -> None:
    op.alter_column('incident_runs', 'status',
               existing_type=sa.Enum('RUNNING', 'WAITING_APPROVAL', 'APPROVED', 'EXECUTING', 'EXECUTED', 'STOPPED', 'COMPLETED', 'REJECTED', 'FAILED', name='runstatus'),
               type_=sa.Enum('RUNNING', 'WAITING_APPROVAL', 'APPROVED', 'EXECUTING', 'EXECUTED', 'STOPPED', 'COMPLETED', 'FAILED', name='runstatus'),
               existing_nullable=False)
