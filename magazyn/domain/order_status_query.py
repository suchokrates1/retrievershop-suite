"""Jedna definicja "ostatniego statusu" zamowienia dla zapytan zbiorczych."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import desc, func, select

from ..models.orders import OrderStatusLog


def latest_status_log_ids():
    """ID ostatniego wpisu statusu kazdego zamowienia.

    Statusy zapisane razem maja ten sam czas, wiec o kolejnosci rozstrzyga id.
    Samo ``max(timestamp)`` zwracalo wtedy oba wpisy.
    """
    ranked = select(
        OrderStatusLog.id.label("id"),
        func.row_number()
        .over(
            partition_by=OrderStatusLog.order_id,
            order_by=(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id)),
        )
        .label("rn"),
    ).subquery()
    return select(ranked.c.id).where(ranked.c.rn == 1)


def latest_status_entry(db, order_id: str) -> OrderStatusLog | None:
    """Ostatni wpis statusu jednego zamowienia."""
    return (
        db.query(OrderStatusLog)
        .filter(OrderStatusLog.order_id == order_id)
        .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
        .first()
    )


def latest_status(db, order_id: str, default: str | None = None) -> str | None:
    entry = latest_status_entry(db, order_id)
    return entry.status if entry else default


def latest_statuses_map(db, order_ids: Sequence[str]) -> dict[str, str]:
    """Ostatni status kazdego z podanych zamowien."""
    if not order_ids:
        return {}
    rows = db.query(OrderStatusLog.order_id, OrderStatusLog.status).filter(
        OrderStatusLog.order_id.in_(list(order_ids)),
        OrderStatusLog.id.in_(latest_status_log_ids()),
    )
    return {row.order_id: row.status for row in rows}


def order_ids_in_status(statuses):
    """ID zamowien, ktorych ostatni status jest jednym z podanych."""
    return select(OrderStatusLog.order_id).where(
        OrderStatusLog.id.in_(latest_status_log_ids()),
        OrderStatusLog.status.in_(statuses),
    )


__all__ = [
    "latest_status",
    "latest_status_entry",
    "latest_status_log_ids",
    "latest_statuses_map",
    "order_ids_in_status",
]
