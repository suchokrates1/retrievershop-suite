"""Potwierdzone powiazania ofert i wiele kodow na rozmiar.

Same kolumny i pusta tabela - potwierdzanie istniejacych ofert robi osobno
``python -m magazyn.scripts.confirm_offer_mappings``.

Revision ID: w4x5y6z7a8b9
Revises: v3w4x5y6z7a8
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "w4x5y6z7a8b9"
down_revision = "v3w4x5y6z7a8"
branch_labels = None
depends_on = None

OFFER_COLUMNS = {
    "catalog_product_id": sa.String(),
    "catalog_synced_at": sa.String(),
    "mapping_source": sa.String(length=16),
    "mapping_confirmed_at": sa.String(),
}


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    existing = _columns("allegro_offers")
    for name, type_ in OFFER_COLUMNS.items():
        if name not in existing:
            op.add_column("allegro_offers", sa.Column(name, type_, nullable=True))
    if "match_source" not in _columns("order_products"):
        op.add_column("order_products", sa.Column("match_source", sa.String(length=16), nullable=True))
    if "product_size_codes" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "product_size_codes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "product_size_id",
                sa.Integer(),
                sa.ForeignKey("product_sizes.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("code", sa.String(), nullable=False),
            sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
            sa.Column("created_at", sa.String(), nullable=True),
            sa.UniqueConstraint("code", name="uq_product_size_codes_code"),
        )
        op.create_index("idx_product_size_codes_size", "product_size_codes", ["product_size_id"])


def downgrade() -> None:
    op.drop_table("product_size_codes")
    op.drop_column("order_products", "match_source")
    for name in OFFER_COLUMNS:
        op.drop_column("allegro_offers", name)
