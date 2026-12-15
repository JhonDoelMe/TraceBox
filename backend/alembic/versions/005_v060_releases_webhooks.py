"""Add resolved_in_release column on issues and project_webhooks table.

Revision ID: 005_v060_releases_webhooks
Revises: 004_v040_security_audit
Create Date: 2026-12-15
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "005_v060_releases_webhooks"
down_revision: str | None = "004_v040_security_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("issues") as batch_op:
        batch_op.add_column(sa.Column("resolved_in_release", sa.String(length=64), nullable=True))

    op.create_table(
        "project_webhooks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=True),
        sa.Column("events_csv", sa.String(length=128), nullable=False, server_default="new_issue,regression"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_project_webhooks_project_id", "project_webhooks", ["project_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_project_webhooks_project_id", table_name="project_webhooks")
    op.drop_table("project_webhooks")

    with op.batch_alter_table("issues") as batch_op:
        batch_op.drop_column("resolved_in_release")
