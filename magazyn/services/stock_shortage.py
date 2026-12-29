"""Sztuki sprzedane, zanim dostawa trafila do systemu.

Towar bywa fizycznie na miejscu, a fakture wpisuje sie pozniej. Sprzedaz przy
zerowym stanie nie ma z czego zejsc, wiec ``Sale.quantity_short`` pamieta
brakujace sztuki. Wpisanie dostawy odejmuje je od razu, inaczej stan bylby
zawyzony o to, co juz wyjechalo.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import func

from ..models.products import ProductSize, Sale

logger = logging.getLogger(__name__)


def _short_sales(session, product_size: ProductSize, since: Optional[datetime]):
    query = session.query(Sale).filter(
        Sale.product_id == product_size.product_id,
        Sale.size == product_size.size,
        Sale.quantity_short > 0,
    )
    if since is not None:
        query = query.filter(Sale.sale_date > since.isoformat())
    return query


def outstanding(session, product_size: ProductSize, since: Optional[datetime] = None) -> int:
    """Ile sprzedanych sztuk nie zeszlo jeszcze ze stanu."""
    return int(
        _short_sales(session, product_size, since)
        .with_entities(func.sum(Sale.quantity_short))
        .scalar()
        or 0
    )


def forgive(
    session,
    product_size: ProductSize,
    limit: Optional[int] = None,
    since: Optional[datetime] = None,
) -> int:
    """Wykresl brakujace sztuki bez zmiany stanu. Zwraca ile wykreslono."""
    left = limit
    cleared = 0
    for sale in _short_sales(session, product_size, since).order_by(Sale.id).with_for_update():
        take = sale.quantity_short if left is None else min(sale.quantity_short, left)
        if take <= 0:
            break
        sale.quantity_short -= take
        cleared += take
        if left is not None:
            left -= take
    return cleared


def settle_delivery(session, product_size: ProductSize, delivered: int) -> int:
    """Odejmij od wpisanej dostawy sztuki juz sprzedane. Zwraca ile odjeto."""
    from .stock_adjust import apply_stock_adjustment

    session.flush()
    limit = min(delivered, product_size.quantity or 0)
    if limit <= 0:
        return 0
    settled = forgive(session, product_size, limit)
    if settled:
        apply_stock_adjustment(
            product_size, delta=-settled, reason="sold_before_delivery", push_woo=False
        )
        logger.info(
            "Odjeto %s szt. sprzedanych przed wpisaniem dostawy: product_id=%s size=%s",
            settled,
            product_size.product_id,
            product_size.size,
        )
    return settled


def settled_message(settled: dict) -> Optional[str]:
    """Komunikat po wpisaniu dostawy albo None, gdy nic nie odjeto."""
    parts = [f"{name} {count} szt." for name, count in settled.items() if count]
    if not parts:
        return None
    return "Od dostawy odjęto sztuki sprzedane przed jej wpisaniem: " + ", ".join(parts)


__all__ = ["forgive", "outstanding", "settle_delivery", "settled_message"]
