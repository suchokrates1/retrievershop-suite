"""Zbieranie zamowien: co jeszcze trzeba zdjac z polek i co juz zebrano.

Zebrane sztuki sa zapisane pod zamowieniem i rozmiarem, nie pod ID pozycji,
bo synchronizacja zamowien usuwa i tworzy pozycje od nowa.
"""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from ..domain.order_status_query import latest_status_log_ids
from ..domain.product_short_names import size_short_name
from ..models.orders import Order, OrderPick, OrderProduct, OrderStatusLog
from ..models.products import ProductSize

PICKING_WINDOW_DAYS = 14
# Etykiete drukujemy tylko dla zamowien do wysylki, wiec tu platnosci juz nie
# sprawdzamy. Samo "pobrano" wymaga wplaty albo pobrania.
LABELLED_STATUSES = ("wydrukowano", "blad_druku")
NEW_STATUS = "pobrano"


def item_key(item: OrderProduct) -> str:
    """Staly klucz produktu, taki sam po ponownej synchronizacji zamowienia."""
    if item.product_size_id:
        return size_key(item.product_size_id)
    raw = f"{item.auction_id or ''}|{item.name or ''}"
    return "name:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def size_key(product_size_id: int) -> str:
    return f"ps:{product_size_id}"


def _open_orders_query(db, now: Optional[float]):
    since = int((time.time() if now is None else now) - PICKING_WINDOW_DAYS * 86400)
    return (
        db.query(Order)
        .join(OrderStatusLog, OrderStatusLog.order_id == Order.order_id)
        .filter(
            OrderStatusLog.id.in_(latest_status_log_ids()),
            Order.date_add >= since,
            or_(
                OrderStatusLog.status.in_(LABELLED_STATUSES),
                (OrderStatusLog.status == NEW_STATUS)
                & or_(Order.payment_done > 0, Order.payment_method_cod.is_(True)),
            ),
        )
        .order_by(Order.date_add, Order.order_id)
    )


def _needed_by_order(db, now: Optional[float]):
    """Kolejne (order_id, klucz, przykladowa pozycja, brakujaca liczba sztuk)."""
    order_ids = [row.order_id for row in _open_orders_query(db, now)]
    if not order_ids:
        return []
    picked = {
        (pick.order_id, pick.item_key): pick.quantity
        for pick in db.query(OrderPick)
        .filter(OrderPick.order_id.in_(order_ids))
        .populate_existing()
    }
    items = (
        db.query(OrderProduct)
        .options(joinedload(OrderProduct.product_size).joinedload(ProductSize.product))
        .filter(OrderProduct.order_id.in_(order_ids))
        .order_by(OrderProduct.id)
        .all()
    )
    grouped: dict[str, dict[str, list]] = defaultdict(dict)
    for item in items:
        entry = grouped[item.order_id].setdefault(item_key(item), [item, 0])
        entry[1] += item.quantity if item.quantity is not None else 1
    needed = []
    for order_id in order_ids:
        for key, (item, quantity) in grouped[order_id].items():
            missing = quantity - picked.get((order_id, key), 0)
            if missing > 0:
                needed.append((order_id, key, item, missing))
    return needed


def picking_list(db, *, now: Optional[float] = None) -> list[dict[str, Any]]:
    """Produkty do zebrania, od najstarszego zamowienia, te same razem."""
    rows: dict[str, dict[str, Any]] = {}
    for order_id, key, item, missing in _needed_by_order(db, now):
        row = rows.get(key)
        if row is None:
            size = item.product_size
            row = rows[key] = {
                "key": key,
                "name": size_short_name(size) if size else (item.name or "Produkt"),
                "quantity": 0,
                "scannable": size is not None,
                "order_ids": [],
            }
        row["quantity"] += missing
        row["order_ids"].append(order_id)
    return list(rows.values())


def pieces_to_pick(db, *, now: Optional[float] = None) -> int:
    """Ile sztuk zostalo do zebrania, tyle samo co "Zostalo" na ekranie zbierania."""
    return sum(row[3] for row in _needed_by_order(db, now))


def pick_item(db, key: str, *, now: Optional[float] = None) -> Optional[str]:
    """Zapisz jedna zebrana sztuke. Zwraca zamowienie albo None, gdy nie szukamy."""
    candidates = [row[0] for row in _needed_by_order(db, now) if row[1] == key]
    for order_id in candidates:
        # Dwa skanery naraz: drugi czeka na blokade i liczy braki od nowa.
        db.query(Order.order_id).filter(Order.order_id == order_id).with_for_update().one()
        still_needed = any(
            row[0] == order_id and row[1] == key for row in _needed_by_order(db, now)
        )
        if not still_needed:
            continue
        pick = _find_pick(db, order_id, key)
        if pick is None:
            db.add(OrderPick(order_id=order_id, item_key=key, quantity=1))
        else:
            pick.quantity += 1
        db.flush()
        return order_id
    return None


def undo_pick(db, order_id: str, key: str) -> bool:
    """Cofnij jedna zebrana sztuke."""
    db.query(Order.order_id).filter(Order.order_id == order_id).with_for_update().first()
    pick = _find_pick(db, order_id, key)
    if pick is None or pick.quantity < 1:
        return False
    pick.quantity -= 1
    db.flush()
    return True


def _find_pick(db, order_id: str, key: str) -> Optional[OrderPick]:
    return (
        db.query(OrderPick)
        .filter(OrderPick.order_id == order_id, OrderPick.item_key == key)
        .populate_existing()
        .first()
    )


__all__ = [
    "PICKING_WINDOW_DAYS",
    "item_key",
    "pick_item",
    "picking_list",
    "pieces_to_pick",
    "size_key",
    "undo_pick",
]
