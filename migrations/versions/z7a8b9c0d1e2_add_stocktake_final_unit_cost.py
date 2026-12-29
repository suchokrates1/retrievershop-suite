"""Cena zakupu pozycji remanentu, zapisana przy zakonczeniu.

Revision ID: z7a8b9c0d1e2
Revises: y6z7a8b9c0d1
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "z7a8b9c0d1e2"
down_revision = "y6z7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("stocktake_items")}
    if "final_unit_cost" not in columns:
        op.add_column(
            "stocktake_items", sa.Column("final_unit_cost", sa.Numeric(10, 2), nullable=True)
        )


def downgrade() -> None:
    op.drop_column("stocktake_items", "final_unit_cost")
