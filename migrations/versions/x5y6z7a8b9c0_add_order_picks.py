"""Zebrane sztuki zamowien (ekran zbierania).

Revision ID: x5y6z7a8b9c0
Revises: w4x5y6z7a8b9
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "x5y6z7a8b9c0"
down_revision = "w4x5y6z7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "order_picks" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "order_picks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "order_id",
            sa.String(),
            sa.ForeignKey("orders.order_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("item_key", sa.String(length=64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("order_id", "item_key", name="uq_order_picks_order_item"),
    )


def downgrade() -> None:
    op.drop_table("order_picks")
