"""Osobne korekty faktur, kwota zwrotu przy zwrocie, ponowne liczenie zysku Allegro.

Revision ID: c0e1c7a5b001
Revises: f0a9e57a7e01
"""

import sqlalchemy as sa
from alembic import op

revision = "c0e1c7a5b001"
down_revision = "f0a9e57a7e01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "invoice_corrections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "order_id", sa.String(),
            sa.ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "return_id", sa.Integer(),
            sa.ForeignKey("returns.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("options_json", sa.Text(), nullable=True),
        sa.Column("wfirma_id", sa.Integer(), nullable=True),
        sa.Column("wfirma_number", sa.String(), nullable=True),
        sa.Column("total", sa.String(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("emailed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("idx_invoice_corrections_order_id", "invoice_corrections", ["order_id"])
    op.create_index("idx_invoice_corrections_return_id", "invoice_corrections", ["return_id"])
    op.add_column("returns", sa.Column("refunded_amount", sa.Numeric(10, 2), nullable=True))
    op.add_column("returns", sa.Column("refunded_delivery", sa.Boolean(), nullable=True))

    # Dotychczasowe korekty: rodzaju nikt nie zapisywal, wiec wynika z historii.
    # 'full' oznacza, ze system sam nie wystawi do zamowienia kolejnej korekty.
    op.execute(
        """
        INSERT INTO invoice_corrections
            (order_id, return_id, kind, reason, wfirma_id, wfirma_number, emailed_at)
        SELECT c.order_id,
               CASE WHEN c.kind = 'return' THEN c.return_id END,
               c.kind, 'Korekta sprzed rejestru korekt', c.wfirma_id, c.wfirma_number,
               CURRENT_TIMESTAMP
        FROM (
            SELECT o.order_id, o.wfirma_correction_id AS wfirma_id,
                   o.wfirma_correction_number AS wfirma_number, r.return_id,
                   CASE
                       WHEN r.unclaimed > 0 OR EXISTS (
                           SELECT 1 FROM order_status_logs s
                           WHERE s.order_id = o.order_id AND s.status = 'anulowano'
                       ) THEN 'full'
                       WHEN o.items_locally_edited AND r.return_id IS NULL THEN 'variant'
                       WHEN o.items_locally_edited OR r.return_id IS NULL THEN 'full'
                       ELSE 'return'
                   END AS kind
            FROM orders o
            LEFT JOIN (
                SELECT order_id,
                       MIN(CASE WHEN refund_processed THEN id END) AS return_id,
                       SUM(CASE WHEN status = 'not_collected' THEN 1 ELSE 0 END) AS unclaimed
                FROM returns GROUP BY order_id
            ) r ON r.order_id = o.order_id
            WHERE o.wfirma_correction_id IS NOT NULL
        ) c
        """
    )
    # Zysk bywal zamykany, zanim Allegro naliczylo wysylke. Cykl policzy go ponownie.
    op.execute(
        """
        UPDATE orders SET real_profit_is_final = FALSE
        WHERE order_id LIKE 'allegro_%' AND real_profit_fee_source = 'api'
          AND real_profit_is_final
        """
    )


def downgrade() -> None:
    op.drop_column("returns", "refunded_delivery")
    op.drop_column("returns", "refunded_amount")
    op.drop_table("invoice_corrections")
