"""Add 48h encrypted key reveal columns and issue_notes table.

Revision ID: 002_v020_keys_notes
Revises: 001_initial_schema
Create Date: 2026-12-14
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "002_v020_keys_notes"
down_revision: str | None = "001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("api_keys") as batch_op:
        batch_op.add_column(sa.Column("encrypted_key", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("reveal_until", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "issue_notes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("issue_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=True),
        sa.Column("author_username", sa.String(length=64), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["issue_id"], ["issues.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_issue_notes_issue_id", "issue_notes", ["issue_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_issue_notes_issue_id", table_name="issue_notes")
    op.drop_table("issue_notes")

    with op.batch_alter_table("api_keys") as batch_op:
        batch_op.drop_column("reveal_until")
        batch_op.drop_column("encrypted_key")
