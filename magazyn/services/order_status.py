"""Serwis statusów zamówień."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Optional

from sqlalchemy import desc

from ..models.orders import Order, OrderStatusLog
from ..notifications.alerts import send_critical_alert
from ..session_hooks import after_commit
from ..status_config import STATUS_EMAIL_MAP, STATUS_HIERARCHY
from .shipment_errors import resolve_shipment_errors


logger = logging.getLogger(__name__)

# Statusy koncowe i to, co wolno po nich ustawic bez ``allow_backwards``.
# Paczka anulowanego zamowienia moze jeszcze wrocic jako zwrot.
TERMINAL_STATUSES = {"anulowano": {"zwrot"}, "zwrot": set()}


def dispatch_status_email(db, order_id: str, status: str) -> None:
    """Wyślij email do klienta przy zmianie statusu zamówienia."""
    email_type = STATUS_EMAIL_MAP.get(status)

    from ..domain.order_platform import is_woo_order
    from .notification_delivery import _mark_email_sent, _was_email_sent

    db.flush()

    order = db.query(Order).filter(Order.order_id == order_id).first()

    # Sklep: jeden mail o zamowieniu, dopiero gdy jest etykieta z numerem paczki.
    # "shipment" pilnuje, zeby "wyslano" nie wyslalo go drugi raz.
    if order is not None and is_woo_order(order):
        if status == "pobrano":
            return
        if status == "wydrukowano":
            email_type = "shipment"

    if not email_type:
        logger.debug("Email dispatch: brak mapowania dla statusu '%s'", status)
        return

    if not order or not order.email:
        logger.warning(
            "Email dispatch: brak zamowienia lub adresu email dla %s", order_id
        )
        return

    if _was_email_sent(order, email_type):
        logger.debug("Email '%s' juz wyslany dla %s - pomijam", email_type, order_id)
        return

    logger.info(
        "Wysylam email '%s' dla zamowienia %s na %s",
        email_type,
        order_id,
        order.email,
    )

    try:
        from .email_service import (
            send_delivery_confirmation,
            send_invoice_correction,
            send_order_confirmation,
            send_shipment_notification,
        )

        sent = False
        delivery = None
        if email_type == "confirmation":
            delivery = send_order_confirmation(order)
        elif email_type == "shipment":
            delivery = send_shipment_notification(order)
        elif email_type == "delivery":
            delivery = send_delivery_confirmation(order)
        elif email_type == "correction":
            delivery = send_invoice_correction(order)

        sent = delivery.success if delivery else False

        if sent and delivery:
            _mark_email_sent(db, order, email_type, delivery)
            logger.info(
                "Email '%s' wyslany dla zamowienia %s (channel=%s)",
                email_type,
                order_id,
                delivery.channel,
            )
        elif delivery:
            logger.warning(
                "Email '%s' NIE wyslany dla zamowienia %s (channel=%s, error=%s)",
                email_type,
                order_id,
                delivery.channel,
                delivery.error,
            )
        else:
            logger.warning(
                "Email '%s' NIE wyslany dla zamowienia %s (send zwrocilo False)",
                email_type,
                order_id,
            )
    except Exception as exc:
        logger.error(
            "Blad wysylki emaila '%s' dla zamowienia %s: %s",
            email_type,
            order_id,
            exc,
            exc_info=True,
        )


def add_order_status(
    db,
    order_id: str,
    status: str,
    skip_if_same: bool = True,
    allow_backwards: bool = False,
    send_email: bool = True,
    *,
    dispatch_email: Callable[[object, str, str], None] = dispatch_status_email,
    **kwargs,
) -> Optional[OrderStatusLog]:
    """Dodaj wpis historii statusu i opcjonalnie wyślij mail statusowy."""
    order = db.query(Order).filter(Order.order_id == order_id).first()

    tracking_number = kwargs.get("tracking_number")
    courier_code = kwargs.get("courier_code")

    if order is not None:
        if tracking_number:
            order.delivery_package_nr = tracking_number
        if courier_code:
            order.courier_code = courier_code

    last_status = (
        db.query(OrderStatusLog)
        .filter(OrderStatusLog.order_id == order_id)
        .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
        .first()
    )

    if skip_if_same and last_status and last_status.status == status:
        return None

    if not allow_backwards and last_status:
        if (
            last_status.status in TERMINAL_STATUSES
            and status != last_status.status
            and status not in TERMINAL_STATUSES[last_status.status]
        ):
            logger.warning(
                "Zamowienie %s jest w statusie koncowym %s - pomijam %s",
                order_id,
                last_status.status,
                status,
            )
            return None

        last_priority = STATUS_HIERARCHY.get(last_status.status, -1)
        new_priority = STATUS_HIERARCHY.get(status, -1)

        if (
            new_priority != 999
            and last_priority != 999
            and last_priority != -1
            and new_priority < last_priority
        ):
            logger.warning(
                "Pominięto cofnięcie statusu zamówienia %s: %s (priorytet %s) -> %s (priorytet %s)",
                order_id,
                last_status.status,
                last_priority,
                status,
                new_priority,
            )
            return None

    log = OrderStatusLog(
        order_id=order_id,
        status=status,
        tracking_number=tracking_number,
        courier_code=courier_code,
        notes=kwargs.get("notes"),
    )
    db.add(log)

    if status != "blad_druku":
        resolve_shipment_errors(db, order_id)

    if send_email:
        dispatch_email(db, order_id, status)

    from ..domain.inventory import FULFILLMENT_STATUSES

    if status in FULFILLMENT_STATUSES:
        _schedule_stock_deduction(db, order_id)

    # allow_backwards = przywrocenie statusu (np. wygasly zwrot), nie doreczenie.
    if status == "dostarczono" and not allow_backwards and order is not None:
        _schedule_woo_delivery_date(db, order)

    return log


def _schedule_woo_delivery_date(db, order) -> None:
    """Po commicie przekaz sklepowi date doreczenia (start 14 dni na odstapienie)."""
    from ..domain.order_platform import is_woo_order

    if not is_woo_order(order):
        return
    woo_order_id = order.external_order_id

    def _push() -> None:
        try:
            from ..woocommerce_api import WooClient
            from ..woocommerce_api.orders import set_order_delivered_at

            set_order_delivered_at(WooClient(), woo_order_id)
        except Exception:
            logger.exception(
                "Nie przekazano daty doreczenia do Woo (zamowienie %s)", woo_order_id
            )

    after_commit(db, _push)


def _schedule_stock_deduction(db, order_id: str) -> None:
    """Zdejmij stan po commicie statusu, raz na zamówienie.

    Osobna sesja, więc nie koliduje z transakcją statusu. Drugi status
    (np. wysłano po spakowano) nie dodaje drugiej sprzedaży, a po błędzie
    jest kolejną próbą.
    """
    from ..domain.inventory import ensure_fulfilled_order_sale

    def _deduct() -> None:
        try:
            ensure_fulfilled_order_sale(order_id)
        except Exception as exc:
            logger.exception("Nie udalo sie zdjac stanu dla %s", order_id)
            send_critical_alert(
                "Stan nie zdjety",
                f"Zamowienie {order_id}: {exc}. Zadna pozycja nie zeszla ze stanu. "
                "Nastepna zmiana statusu sprobuje ponownie.",
            )

    after_commit(db, _deduct)


def latest_statuses_map(db, order_ids: Sequence[str]) -> dict[str, str]:
    """Najnowszy status kazdego zamowienia (timestamp DESC, id DESC)."""
    if not order_ids:
        return {}

    logs = (
        db.query(OrderStatusLog)
        .filter(OrderStatusLog.order_id.in_(list(order_ids)))
        .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
        .all()
    )
    latest: dict[str, str] = {}
    for log in logs:
        if log.order_id not in latest:
            latest[log.order_id] = log.status
    return latest


__all__ = ["add_order_status", "dispatch_status_email", "latest_statuses_map"]