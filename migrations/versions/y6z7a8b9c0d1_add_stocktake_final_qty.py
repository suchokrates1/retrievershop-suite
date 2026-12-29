"""Stan koncowy pozycji remanentu, zapisany przy zakonczeniu.

Revision ID: y6z7a8b9c0d1
Revises: x5y6z7a8b9c0
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "y6z7a8b9c0d1"
down_revision = "x5y6z7a8b9c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("stocktake_items")}
    if "final_qty" not in columns:
        op.add_column("stocktake_items", sa.Column("final_qty", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("stocktake_items", "final_qty")
