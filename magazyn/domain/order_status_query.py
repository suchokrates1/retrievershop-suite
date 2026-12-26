"""Jedna definicja "ostatniego statusu" zamowienia dla zapytan zbiorczych."""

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


__all__ = ["latest_status_log_ids"]
