"""Index attendance records by parent session for rollups and roster reads.

Revision ID: c3d5e7f9a2b4
Revises: a2c4e6f8b1d3
Create Date: 2026-11-21 16:42:59.000000
"""
from typing import Sequence, Union

from alembic import op


revision: str = "c3d5e7f9a2b4"
down_revision: Union[str, Sequence[str], None] = "a2c4e6f8b1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Concurrent creation avoids holding a write-blocking table lock while the
    # attendance table is indexed on a live PostgreSQL deployment.
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            "ix_attendancerecord_session_id ON attendancerecord (session_id)"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_attendancerecord_session_id")
