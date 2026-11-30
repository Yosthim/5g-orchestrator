"""Auditoría F5: testbed_events y admission_rejections.

Revision ID: 0002
Revises: 0001
Create Date: Fase 5 — Robustez

Debe mantenerse 1:1 con ``app/db/models.py`` (sección 5 del documento maestro).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "testbed_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("testbed_id", sa.String(), sa.ForeignKey("testbeds.id"), nullable=False),
        sa.Column("from_state", sa.String(), nullable=True),
        sa.Column("to_state", sa.String(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_testbed_events_testbed_id", "testbed_events", ["testbed_id"])
    op.create_table(
        "admission_rejections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("flavor_id", sa.String(), nullable=False),
        sa.Column("requested", sa.Text(), nullable=False),
        sa.Column("available", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("admission_rejections")
    op.drop_index("ix_testbed_events_testbed_id", table_name="testbed_events")
    op.drop_table("testbed_events")
