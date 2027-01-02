"""Skutki uboczne uruchamiane dopiero po zapisie transakcji.

``after_commit`` odklada dzialanie (alert, mail, zapytanie do API) do chwili, gdy
dane sa juz w bazie. Po wycofaniu transakcji odlozone dzialania przepadaja.

Stan w sklepie aktualizujemy tylko stad: kazda zmiana ilosci, nowe zamowienie i
anulowanie wysylaja do Woo ilosc pomniejszona o sztuki sprzedane, a niespakowane.
"""

from __future__ import annotations

import logging
from typing import Callable

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from .models.orders import OrderProduct, OrderStatusLog
from .models.products import ProductSize

logger = logging.getLogger(__name__)

_CALLBACKS = "after_commit_callbacks"
_WOO_SIZES = "woo_stock_sizes"
# Wieksze zmiany (import arkusza, remanent) dosyla codzienne uzgodnienie stanow.
MAX_WOO_PUSHES = 30
# Statusy, ktore zmieniaja liczbe sztuk czekajacych na spakowanie bez zmiany stanu.
_RESERVATION_STATUSES = frozenset({"pobrano", "anulowano"})


def after_commit(session: Session, callback: Callable[[], None]) -> None:
    """Uruchom ``callback`` raz, po zapisie biezacej transakcji."""
    session.info.setdefault(_CALLBACKS, []).append(callback)


@event.listens_for(Session, "after_commit")
def _run_callbacks(session: Session) -> None:
    callbacks = session.info.pop(_CALLBACKS, [])
    size_ids = session.info.pop(_WOO_SIZES, None)
    for callback in callbacks:
        try:
            callback()
        except Exception:
            logger.exception("Blad dzialania po zapisie transakcji")
    if size_ids:
        _push_woo_stock(size_ids)


@event.listens_for(Session, "after_rollback")
def _forget_callbacks(session: Session) -> None:
    session.info.pop(_CALLBACKS, None)
    session.info.pop(_WOO_SIZES, None)


@event.listens_for(Session, "after_flush")
def _collect_stock_changes(session: Session, _context) -> None:
    size_ids: set[int] = set()
    for row in [*session.new, *session.dirty]:
        if isinstance(row, ProductSize):
            if row.woo_variation_id and inspect(row).attrs.quantity.history.has_changes():
                size_ids.add(row.id)
        elif isinstance(row, OrderProduct):
            state = inspect(row).attrs
            if state.product_size_id.history.has_changes():
                size_ids.update(filter(None, state.product_size_id.history.sum()))
            elif row.product_size_id and state.quantity.history.has_changes():
                size_ids.add(row.product_size_id)
        elif isinstance(row, OrderStatusLog) and row.status in _RESERVATION_STATUSES:
            size_ids.update(
                session.connection().scalars(
                    select(OrderProduct.product_size_id).where(
                        OrderProduct.order_id == row.order_id,
                        OrderProduct.product_size_id.isnot(None),
                    )
                )
            )
    if size_ids:
        session.info.setdefault(_WOO_SIZES, set()).update(size_ids)


def _push_woo_stock(size_ids: set[int]) -> None:
    if len(size_ids) > MAX_WOO_PUSHES:
        logger.info("Zmiana %s stanow: sklep zaktualizuje uzgodnienie", len(size_ids))
        return
    from .services.woo_stock_reconcile import maybe_push_woo_stock

    for size_id in sorted(size_ids):
        maybe_push_woo_stock(size_id)


__all__ = ["after_commit"]
