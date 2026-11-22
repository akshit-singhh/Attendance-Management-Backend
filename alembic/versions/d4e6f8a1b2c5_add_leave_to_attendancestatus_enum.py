"""Add LEAVE to attendancestatus enum

Revision ID: d4e6f8a1b2c5
Revises: c3d5e7f9a2b4
Create Date: 2026-11-22 03:32:00.000000
"""
from typing import Sequence, Union

from alembic import op


revision: str = "d4e6f8a1b2c5"
down_revision: Union[str, Sequence[str], None] = "c3d5e7f9a2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE attendancestatus ADD VALUE IF NOT EXISTS 'LEAVE'")


def downgrade() -> None:
    # PostgreSQL does not support dropping enum values directly via ALTER TYPE
    pass
