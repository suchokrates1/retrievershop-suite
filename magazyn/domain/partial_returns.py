"""Zamowienia oddane tylko w czesci: co klient zatrzymal i ile to warte.

Zakonczony zwrot calego zamowienia wypada ze sprzedazy. Przy zwrocie czesci
odejmujemy tylko oddane sztuki: ich cene, koszt zakupu i proporcjonalna czesc
oplat. Koszt pakowania zostaje w calosci, bo paczka i tak wyszla.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Dict, Optional

from ..db import TWOPLACES
from ..models.orders import Order, OrderProduct
from ..models.products import Sale
from ..models.returns import Return
from ..status_config import STATS_EXCLUDED_STATUSES
from .order_status_query import order_ids_in_status

logger = logging.getLogger(__name__)

ZERO = Decimal("0")


@dataclass(frozen=True)
class PartialReturn:
    order: Any
    kept_quantity: int
    refunded: Decimal  # cena oddanych sztuk
    kept_share: Decimal  # udzial zatrzymanych sztuk w wartosci towaru
    known_cost: Decimal  # koszt oddanych sztuk znany ze sprzedazy
    unknown_cost_share: Decimal  # udzial wartosci oddanych sztuk bez znanego kosztu

    def adjust(self, breakdown):
        """Rozbicie zysku calego zamowienia -> tylko zatrzymane sztuki."""
        returned_cost = (
            self.known_cost + breakdown.purchase_cost * self.unknown_cost_share
        )
        sale_price = max(breakdown.sale_price - self.refunded, ZERO)
        cost = max(breakdown.purchase_cost - returned_cost, ZERO).quantize(TWOPLACES)
        fees = (breakdown.allegro_fees * self.kept_share).quantize(TWOPLACES)
        return replace(
            breakdown,
            sale_price=sale_price,
            purchase_cost=cost,
            allegro_fees=fees,
            profit=sale_price - cost - fees - breakdown.packaging_cost,
        )


def _find_line(lines, left, item, quantity) -> Optional[OrderProduct]:
    offer_id = item.get("offerId") or item.get("offer_id") or item.get("auction_id")
    for attribute, value in (
        ("product_size_id", item.get("product_size_id")),
        ("auction_id", offer_id),
        ("ean", item.get("ean")),
        ("name", item.get("name")),
    ):
        if not value:
            continue
        for line in lines:
            if str(getattr(line, attribute) or "") == str(value) and left[line.id] >= quantity:
                return line
    return None


def _build(order, lines, returns, unit_costs) -> Optional[PartialReturn]:
    left = {line.id: line.quantity or 0 for line in lines}
    total_quantity = sum(left.values())
    total_value = sum(
        (Decimal(str(line.price_brutto or 0)) * (line.quantity or 0) for line in lines), ZERO
    )
    items = [item for ret in returns for item in json.loads(ret.items_json or "[]")]
    if not items or total_value <= 0:
        return None
    # Bez dopasowania linii wystarczy ilosc: oddano wszystko, wiec nic nie zostalo.
    if sum(int(item.get("quantity", 1)) for item in items) >= total_quantity:
        return None

    refunded = known_cost = unknown_value = ZERO
    for item in items:
        quantity = int(item.get("quantity", 1))
        line = _find_line(lines, left, item, quantity)
        if line is None:
            logger.warning(
                "Zwrot czesciowy %s: nie rozpoznano pozycji %s, pomijam cale zamowienie",
                order.order_id,
                item.get("name"),
            )
            return None
        left[line.id] -= quantity
        value = Decimal(str(line.price_brutto or 0)) * quantity
        refunded += value
        size = line.product_size
        unit_cost = (
            unit_costs.get((order.order_id, size.product_id, size.size)) if size else None
        )
        if unit_cost:
            known_cost += unit_cost * quantity
        else:
            unknown_value += value

    return PartialReturn(
        order=order,
        kept_quantity=sum(left.values()),
        refunded=refunded,
        kept_share=(total_value - refunded) / total_value,
        known_cost=known_cost,
        unknown_cost_share=unknown_value / total_value,
    )


def load_partial_returns(
    db, start_ts: Optional[int] = None, end_ts: Optional[int] = None
) -> Dict[str, PartialReturn]:
    """Zamowienia z zakonczonym zwrotem tylko czesci sztuk, wedlug daty zakupu."""
    query = (
        db.query(Return, Order)
        .join(Order, Order.order_id == Return.order_id)
        .filter(
            Return.status == "completed",
            Order.date_add.isnot(None),
            ~Order.order_id.in_(order_ids_in_status(sorted(STATS_EXCLUDED_STATUSES))),
        )
    )
    if start_ts is not None:
        query = query.filter(Order.date_add >= start_ts)
    if end_ts is not None:
        query = query.filter(Order.date_add < end_ts)

    orders: Dict[str, Any] = {}
    returns = defaultdict(list)
    for ret, order in query.all():
        orders[order.order_id] = order
        returns[order.order_id].append(ret)
    if not orders:
        return {}

    lines = defaultdict(list)
    for line in db.query(OrderProduct).filter(OrderProduct.order_id.in_(orders)).all():
        lines[line.order_id].append(line)

    sold = defaultdict(lambda: [ZERO, 0])
    for sale in db.query(Sale).filter(Sale.order_id.in_(orders)).all():
        entry = sold[(sale.order_id, sale.product_id, sale.size)]
        entry[0] += Decimal(str(sale.purchase_cost or 0))
        entry[1] += sale.quantity or 0
    unit_costs = {key: cost / qty for key, (cost, qty) in sold.items() if cost > 0 and qty}

    result = {}
    for order_id, order in orders.items():
        partial = _build(order, lines[order_id], returns[order_id], unit_costs)
        if partial is not None:
            result[order_id] = partial
    return result


__all__ = ["PartialReturn", "load_partial_returns"]
