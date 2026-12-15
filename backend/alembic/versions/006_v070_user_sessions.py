"""Add last_login_at, last_login_ip, and tokens_valid_after columns on users.

Revision ID: 006_v070_user_sessions
Revises: 005_v060_releases_webhooks
Create Date: 2026-12-15
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "006_v070_user_sessions"
down_revision: str | None = "005_v060_releases_webhooks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("last_login_ip", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("tokens_valid_after", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("tokens_valid_after")
        batch_op.drop_column("last_login_ip")
        batch_op.drop_column("last_login_at")
