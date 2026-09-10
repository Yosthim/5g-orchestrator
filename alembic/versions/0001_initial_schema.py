"""Schema inicial: users, templates, flavors, testbeds.

Revision ID: 0001
Revises:
Create Date: Fase 0 — Andamiaje

Debe mantenerse 1:1 con ``app/db/models.py`` (sección 5 del documento maestro).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False, server_default="student"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("chart_path", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("cnf_list", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_templates_created_by"),
        sa.UniqueConstraint("name", "version", name="uq_templates_name_version"),
    )

    op.create_table(
        "flavors",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("cpu", sa.String(), nullable=False),
        sa.Column("memory", sa.String(), nullable=False),
        sa.Column("max_pods", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
    )

    op.create_table(
        "testbeds",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("template_id", sa.Integer(), nullable=False),
        sa.Column("flavor_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("namespace", sa.String(), nullable=False),
        sa.Column("helm_release", sa.String(), nullable=False, server_default="core"),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("state_reason", sa.Text(), nullable=True),
        sa.Column("network_config", sa.Text(), nullable=False),
        sa.Column("external_ip", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_testbeds_user_id"),
        sa.ForeignKeyConstraint(
            ["template_id"], ["templates.id"], name="fk_testbeds_template_id"
        ),
        sa.ForeignKeyConstraint(["flavor_id"], ["flavors.id"], name="fk_testbeds_flavor_id"),
        sa.UniqueConstraint("namespace", name="uq_testbeds_namespace"),
        sa.UniqueConstraint("user_id", "name", name="uq_testbeds_user_name"),
    )
    op.create_index(
        "ux_testbeds_external_ip_activo",
        "testbeds",
        ["external_ip"],
        unique=True,
        sqlite_where=sa.text("state != 'TERMINATED'"),
        postgresql_where=sa.text("state != 'TERMINATED'"),
    )


def downgrade() -> None:
    op.drop_index("ux_testbeds_external_ip_activo", table_name="testbeds")
    op.drop_table("testbeds")
    op.drop_table("flavors")
    op.drop_table("templates")
    op.drop_table("users")
