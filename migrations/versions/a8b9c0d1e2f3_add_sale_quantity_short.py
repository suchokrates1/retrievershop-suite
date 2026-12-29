"""Sztuki sprzedane przy zerowym stanie, czekajace na wpisanie dostawy.

Revision ID: a8b9c0d1e2f3
Revises: z7a8b9c0d1e2
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "a8b9c0d1e2f3"
down_revision = "z7a8b9c0d1e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("sales")}
    if "quantity_short" not in columns:
        op.add_column(
            "sales",
            sa.Column("quantity_short", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    op.drop_column("sales", "quantity_short")
