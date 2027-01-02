"""Podstawowe operacje na zwrotach zapisanych w bazie."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, desc, func, or_

from ..db import get_session
from ..domain.returns import (
    NEVER_SHIPPED_DELIVERED_NOTE,
    PACKAGE_LEFT_WAREHOUSE_STATUSES,
    RETURN_STATUS_CANCELLED,
    RETURN_STATUS_DELIVERED,
    RETURN_STATUS_IN_TRANSIT,
    RETURN_STATUS_NOT_COLLECTED,
    RETURN_STATUS_PENDING,
)
from ..models.orders import Order, OrderStatusLog
from ..models.returns import Return, ReturnStatusLog
from ..domain.order_platform import is_woo_order
from .return_notifications import get_order_products_summary

logger = logging.getLogger(__name__)

SELF_SHIPPED_EXPIRY_DAYS = 45


def add_return_status_log(db, return_id: int, status: str, notes: str = None) -> None:
    """Dodaj wpis do historii statusow zwrotu."""
    db.add(ReturnStatusLog(return_id=return_id, status=status, notes=notes))


def find_return(
    db, order_id: str, return_id: Optional[int] = None, *, lock: bool = False
) -> Optional[Return]:
    """Zwrot do obslugi: wskazany, a bez wskazania pierwszy nierozliczony.

    ``lock`` blokuje wszystkie zwroty zamowienia do konca transakcji.
    """
    query = db.query(Return).filter(Return.order_id == order_id).order_by(Return.id)
    if lock:
        query = query.populate_existing().with_for_update()
    rows = query.all()
    if return_id:
        return next((row for row in rows if row.id == int(return_id)), None)
    active = [row for row in rows if row.status != RETURN_STATUS_CANCELLED]
    unsettled = [row for row in active if not row.refund_processed]
    if unsettled:
        return unsettled[0]
    return (active or rows or [None])[-1]


def _return_to_update(
    db, order_id: str, allegro_return_id: Optional[str], woo_withdrawal_id: Optional[str]
) -> Optional[Return]:
    """Zwrot, ktorego dotyczy zgloszenie. ``None``: to nowy zwrot.

    Zgloszenie z wlasnym numerem dolacza najwyzej do nierozliczonego zwrotu bez numeru.
    """
    rows = db.query(Return).filter(Return.order_id == order_id).order_by(Return.id.desc()).all()
    withdrawal = str(woo_withdrawal_id) if woo_withdrawal_id else None
    for row in rows:
        if withdrawal and row.woo_withdrawal_id == withdrawal:
            return row
        if allegro_return_id and row.allegro_return_id == allegro_return_id:
            return row
    active = [row for row in rows if row.status != RETURN_STATUS_CANCELLED]
    if not withdrawal and not allegro_return_id:
        return active[0] if active else None
    return next(
        (
            row for row in active
            if not row.refund_processed and not row.woo_withdrawal_id and not row.allegro_return_id
        ),
        None,
    )


def create_return_from_order(
    order: Order,
    tracking_number: str = None,
    allegro_return_id: str = None,
    return_carrier: str = None,
    status: str = RETURN_STATUS_PENDING,
    notes: str = None,
    *,
    woo_withdrawal_id: str = None,
    items: Optional[List[Dict]] = None,
    customer_name: str = None,
    log: Optional[logging.Logger] = None,
) -> Optional[Return]:
    """Utworz rekord zwrotu na podstawie zamowienia."""
    active_logger = log or logger

    with get_session() as db:
        order_id = getattr(order, "order_id", None) or str(order)
        db_order = db.query(Order).filter(Order.order_id == order_id).first()
        if not db_order:
            active_logger.error("create_return_from_order: brak zamowienia %s", order_id)
            return None

        existing = _return_to_update(db, order_id, allegro_return_id, woo_withdrawal_id)
        if existing:
            updated = False
            if tracking_number and existing.return_tracking_number != tracking_number:
                existing.return_tracking_number = tracking_number
                updated = True
            if return_carrier and existing.return_carrier != return_carrier:
                existing.return_carrier = return_carrier
                updated = True
            if allegro_return_id and existing.allegro_return_id != allegro_return_id:
                existing.allegro_return_id = allegro_return_id
                updated = True
            if woo_withdrawal_id and existing.woo_withdrawal_id != str(woo_withdrawal_id):
                existing.woo_withdrawal_id = str(woo_withdrawal_id)
                updated = True
            # Zwrotu rozliczonego ani juz nadanego nie cofamy do wczesniejszego etapu.
            if (
                status
                and status not in (existing.status, RETURN_STATUS_PENDING)
                and not existing.refund_processed
            ):
                existing.status = status
                add_return_status_log(
                    db,
                    existing.id,
                    status,
                    notes or f"Aktualizacja zwrotu dla zamowienia {order_id}",
                )
                updated = True
            if notes and existing.notes != notes:
                existing.notes = notes
                updated = True
            if items is not None:
                new_items = json.dumps(items, ensure_ascii=False)
                if existing.items_json != new_items:
                    existing.items_json = new_items
                    updated = True
            if updated:
                db.commit()
            active_logger.info(
                "Zwrot dla zamowienia %s juz istnieje (ID: %s)",
                order_id,
                existing.id,
            )
            return existing

        resolved_items = (
            items if items is not None else get_order_products_summary(db_order)
        )
        # Sklep nie ma API zwrotow Allegro: kwote liczymy z cen pozycji.
        if items is None and is_woo_order(db_order):
            for item, product in zip(resolved_items, db_order.products):
                if product.price_brutto is not None:
                    item["price_brutto"] = float(product.price_brutto)
        return_record = Return(
            order_id=order_id,
            status=status,
            customer_name=customer_name or db_order.customer_name,
            items_json=json.dumps(resolved_items, ensure_ascii=False),
            return_tracking_number=tracking_number,
            return_carrier=return_carrier,
            allegro_return_id=allegro_return_id,
            woo_withdrawal_id=str(woo_withdrawal_id) if woo_withdrawal_id else None,
            notes=notes,
        )
        db.add(return_record)
        db.flush()

        add_return_status_log(
            db,
            return_record.id,
            status,
            notes or f"Utworzono zwrot dla zamowienia {order_id}",
        )

        db.commit()
        active_logger.info("Utworzono zwrot #%s dla zamowienia %s", return_record.id, order_id)
        return return_record


def expire_stale_returns(*, log: Optional[logging.Logger] = None) -> Dict[str, int]:
    """Zamknij zwroty bez nadanej paczki po 16 dniach od zgloszenia.

    Paczka nadana przez klienta na wlasna reke nie ma u nas numeru, wiec czeka dluzej.
    """
    from .order_status import add_order_status

    active_logger = log or logger
    stats = {"expired": 0, "errors": 0}
    now = datetime.utcnow()

    with get_session() as db:
        stale_returns = db.query(Return).filter(
            Return.status == RETURN_STATUS_PENDING,
            Return.return_tracking_number.is_(None),
            or_(
                and_(
                    func.coalesce(Return.return_ship_method, "") != "self",
                    Return.created_at < now - timedelta(days=16),
                ),
                Return.created_at < now - timedelta(days=SELF_SHIPPED_EXPIRY_DAYS),
            ),
        ).all()

        for return_record in stale_returns:
            try:
                return_record.status = RETURN_STATUS_CANCELLED
                add_return_status_log(
                    db,
                    return_record.id,
                    RETURN_STATUS_CANCELLED,
                    "Zwrot wygasl - brak paczki w terminie od zgloszenia",
                )
                db.flush()
                stats["expired"] += 1
                other = find_return(db, return_record.order_id)
                if other and other.status != RETURN_STATUS_CANCELLED:
                    continue
                add_order_status(
                    db,
                    return_record.order_id,
                    "dostarczono",
                    allow_backwards=True,
                    notes="Zwrot wygasl (brak nadania w terminie) - przywrocono status zakonczonego zamowienia",
                )
                active_logger.info(
                    "Zwrot #%s (zamowienie %s) wygasl - brak paczki w terminie",
                    return_record.id,
                    return_record.order_id,
                )
            except Exception as exc:
                active_logger.error("Blad wygaszania zwrotu #%s: %s", return_record.id, exc)
                stats["errors"] += 1
        db.commit()

    return stats


def get_return_by_order_id(order_id: str) -> Optional[Return]:
    """Pobierz zwrot po ID zamowienia."""
    with get_session() as db:
        return db.query(Return).filter(Return.order_id == order_id).first()


def get_returns_list(status: str = None, limit: int = 50) -> List[Return]:
    """Pobierz liste zwrotow z opcjonalnym filtrem statusu."""
    with get_session() as db:
        query = db.query(Return)
        if status:
            query = query.filter(Return.status == status)
        return query.order_by(desc(Return.created_at)).limit(limit).all()


def order_package_never_shipped(db, order_id: str) -> bool:
    """True gdy paczka nigdy nie opuscila magazynu (brak statusu kurierskiego)."""
    hit = (
        db.query(OrderStatusLog.id)
        .filter(
            OrderStatusLog.order_id == order_id,
            OrderStatusLog.status.in_(PACKAGE_LEFT_WAREHOUSE_STATUSES),
        )
        .first()
    )
    return hit is None


def promote_never_shipped_return_to_delivered(
    db,
    return_record: Return,
    *,
    notes: str | None = None,
) -> bool:
    """Jesli klient anulowal przed nadaniem — oznacz zwrot jako odebrany.

    Paczka nie wyruszyła, wiec nie czekamy na paczke zwrotna.
    """
    if return_record.status not in {RETURN_STATUS_PENDING, RETURN_STATUS_IN_TRANSIT}:
        return False
    if not order_package_never_shipped(db, return_record.order_id):
        return False
    return_record.status = RETURN_STATUS_DELIVERED
    add_return_status_log(
        db,
        return_record.id,
        RETURN_STATUS_DELIVERED,
        notes or NEVER_SHIPPED_DELIVERED_NOTE,
    )
    return True


def mark_return_as_delivered(
    return_id: int,
    *,
    notes: str | None = None,
    log: Optional[logging.Logger] = None,
) -> bool:
    """Recznie oznacz zwrot jako dostarczony."""
    active_logger = log or logger

    with get_session() as db:
        return_record = db.query(Return).filter(Return.id == return_id).first()
        if not return_record:
            return False

        if return_record.status == RETURN_STATUS_DELIVERED:
            return True

        if order_package_never_shipped(db, return_record.order_id):
            log_notes = notes or NEVER_SHIPPED_DELIVERED_NOTE
        else:
            log_notes = notes or "Reczne oznaczenie jako dostarczone"

        return_record.status = RETURN_STATUS_DELIVERED
        add_return_status_log(
            db,
            return_record.id,
            RETURN_STATUS_DELIVERED,
            log_notes,
        )
        db.commit()

        active_logger.info("Zwrot #%s oznaczony jako dostarczony", return_id)
        return True


def mark_return_as_not_collected(
    return_id: int,
    *,
    notes: str = "Oznaczono jako nieodebrany zwrot",
    log: Optional[logging.Logger] = None,
) -> bool:
    """Recznie oznacz zwrot jako nieodebrany przez klienta."""
    active_logger = log or logger

    with get_session() as db:
        return_record = db.query(Return).filter(Return.id == return_id).first()
        if not return_record:
            return False

        if return_record.status == RETURN_STATUS_NOT_COLLECTED:
            return True

        return_record.status = RETURN_STATUS_NOT_COLLECTED
        add_return_status_log(
            db,
            return_record.id,
            RETURN_STATUS_NOT_COLLECTED,
            notes,
        )
        db.commit()

        active_logger.info("Zwrot #%s oznaczony jako nieodebrany", return_id)
        return True


__all__ = [
    "add_return_status_log",
    "create_return_from_order",
    "expire_stale_returns",
    "find_return",
    "get_return_by_order_id",
    "get_returns_list",
    "mark_return_as_not_collected",
    "mark_return_as_delivered",
    "order_package_never_shipped",
    "promote_never_shipped_return_to_delivered",
]