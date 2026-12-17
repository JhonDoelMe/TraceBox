"""v0.9.1: project owner_id for multi-tenant self-service workspaces

Revision ID: 009_v091_project_owner
Revises: 008_v090_team_google_oauth
Create Date: 2026-12-18 00:05:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "009_v091_project_owner"
down_revision = "008_v090_team_google_oauth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.add_column(sa.Column("owner_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_projects_owner_id", ["owner_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_projects_owner_id_users",
            "users",
            ["owner_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.drop_constraint("fk_projects_owner_id_users", type_="foreignkey")
        batch_op.drop_index("ix_projects_owner_id")
        batch_op.drop_column("owner_id")
