"""Anulowanie zamowienia z karty (quick action)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import desc

from .. import allegro_api
from ..db import get_session
from ..domain.order_platform import is_woo_order
from ..domain.product_codes import find_size_by_code
from ..models.invoices import CORRECTION_FULL
from ..models.orders import Order, OrderStatusLog
from ..models.products import ProductSize, Sale
from ..notifications.alerts import send_critical_alert
from ..session_hooks import after_commit
from ..settings_store import settings_store
from .invoice_corrections import order_corrections, queue_correction
from .order_status import add_order_status
from .print_agent_storage import remove_order_labels
from .return_refunds import _is_cod_order
from .return_stock import _restore_stock_for_return_item

logger = logging.getLogger(__name__)

LABELLED_STATUSES = frozenset({"wydrukowano", "spakowano"})
CANCEL_ALLOWED_STATUSES = frozenset({
    "pobrano",
    "nieoplacone",
    "wydrukowano",
    "spakowano",
    "blad_druku",
})


@dataclass(frozen=True)
class OrderCancelResult:
    message: str
    category: str
    not_found: bool = False
    details: dict[str, Any] = field(default_factory=dict)


def can_cancel_order(current_status: str) -> bool:
    return current_status in CANCEL_ALLOWED_STATUSES


def _current_order_status(db, order_id: str) -> str:
    last = (
        db.query(OrderStatusLog)
        .filter(OrderStatusLog.order_id == order_id)
        .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
        .first()
    )
    return last.status if last else "pobrano"


def _restore_stock_for_order(db, order: Order) -> list[str]:
    """Przywroc stan dla pozycji zamowienia, jesli byly Sale."""
    restored: list[str] = []
    sales_exist = (
        db.query(Sale.id).filter(Sale.order_id == order.order_id).first() is not None
    )
    if not sales_exist:
        return restored

    for op in order.products:
        qty = int(op.quantity or 1)
        if qty <= 0:
            continue
        product_size = None
        if op.product_size_id:
            product_size = db.query(ProductSize).filter(
                ProductSize.id == op.product_size_id
            ).first()
        if not product_size and op.ean:
            product_size = find_size_by_code(db, op.ean)
        if not product_size:
            logger.warning(
                "Anulowanie %s: brak ProductSize dla pozycji %s",
                order.order_id,
                op.id,
            )
            continue
        _restore_stock_for_return_item(db, order.order_id, product_size, qty)
        restored.append(f"{op.name or product_size.barcode} +{qty}")
    return restored


def mark_cancelled(
    db,
    order: Order,
    *,
    notes: str,
    send_email: bool = True,
    alert: bool = True,
) -> list[str]:
    """Jedyna droga do statusu ``anulowano``: status, zwrot na stan, kolejka druku.

    Zwraca opis pozycji przywroconych na stan. Wysylki juz nadanej nie przywracamy:
    towar jest w drodze i wroci jako zwrot.
    """
    lock_order(db, order.order_id)
    current = _current_order_status(db, order.order_id)
    if current == "anulowano":
        return []

    restored = _restore_stock_for_order(db, order) if can_cancel_order(current) else []
    remove_order_labels(db, order.order_id)
    add_order_status(
        db, order.order_id, "anulowano", allow_backwards=True, notes=notes, send_email=send_email
    )
    if alert and current in LABELLED_STATUSES:
        _alert_after_commit(db, order, current)
    return restored


def lock_order(db, order_id: str) -> None:
    """Zablokuj zamowienie do konca transakcji (na SQLite nic nie robi)."""
    db.query(Order.order_id).filter(Order.order_id == order_id).with_for_update().first()


def apply_external_status(db, order_id: str, status: str, *, notes: str):
    """Status z Allegro lub sklepu. Anulowanie idzie wspolna droga."""
    if status == "anulowano":
        order = db.get(Order, order_id)
        if order is None or _current_order_status(db, order_id) in ("anulowano", "zwrot"):
            return None
        mark_cancelled(db, order, notes=notes)
        return True
    return add_order_status(
        db,
        order_id,
        status,
        notes=notes,
        allow_backwards=status == "pobrano" and _cancelled_as_unpaid(db, order_id),
    )


def _cancelled_as_unpaid(db, order_id: str) -> bool:
    """Anulowane za brak wplaty. Spozniona wplata wraca je do realizacji."""
    last_two = (
        db.query(OrderStatusLog.status)
        .filter(OrderStatusLog.order_id == order_id)
        .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
        .limit(2)
        .all()
    )
    return [row.status for row in last_two] == ["anulowano", "nieoplacone"]


def _alert_after_commit(db, order: Order, previous_status: str) -> None:
    who = order.delivery_fullname or order.order_id
    body = f"Zamowienie {order.order_id} anulowane, a etykieta juz jest ({previous_status})."
    if order.wfirma_invoice_id and not order_corrections(db, order.order_id, CORRECTION_FULL):
        body += " Ma fakture bez korekty."

    after_commit(db, lambda: send_critical_alert(f"NIE WYSYLAJ: {who}", body))


def process_cancel_refund(order: Order, reason: str) -> tuple[bool, str]:
    """Zwrot pieniedzy przy anulowaniu (bez rekordu Return)."""
    if is_woo_order(order):
        return _refund_woo_order(order, reason)

    if not order.external_order_id:
        return False, "Brak external_order_id — nie mozna zainicjowac zwrotu Allegro"

    if _is_cod_order(order):
        return False, (
            "Zamowienie pobraniowe: zaznacz „Zwrócono pieniądze” "
            "(przelew reczny) albo rozlicz zwrot osobno."
        )

    access_token = settings_store.settings.ALLEGRO_ACCESS_TOKEN
    if not access_token:
        return False, "Brak tokenu Allegro — zaloguj sie lub zaznacz „Zwrócono pieniądze”"

    success, message, _ = allegro_api.initiate_refund(
        access_token=access_token,
        return_id=None,
        order_external_id=order.external_order_id,
        line_items=None,
        delivery_cost_covered=True,
        reason=reason or "Anulowanie zamowienia",
        # Stale id: drugie klikniecie nie zwraca pieniedzy drugi raz.
        command_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"retrievershop:cancel:{order.order_id}")),
    )
    return success, message


def _refund_woo_order(order: Order, reason: str) -> tuple[bool, str]:
    from ..woocommerce_api.refunds import create_order_refund, list_order_refunds

    if _is_cod_order(order):
        return False, "Zamowienie pobraniowe: nie ma czego zwracac, zaznacz „Zwrócono pieniądze”"

    paid = Decimal(str(order.payment_done or 0))
    woo_id = order.external_order_id or order.order_id
    try:
        refunded = sum(
            (abs(Decimal(str(row.get("amount") or 0))) for row in list_order_refunds(woo_id)),
            Decimal("0"),
        )
    except Exception as exc:
        return False, f"Nie sprawdzono zwrotow w sklepie: {exc}"
    left = paid - refunded
    if left <= 0:
        return True, "pieniadze zwrocone wczesniej w sklepie"
    result = create_order_refund(woo_id, amount=left, reason=reason or "Anulowanie zamowienia")
    if not result.get("success"):
        return False, result.get("error") or "Blad zwrotu w sklepie"
    return True, f"{left} PLN przez sklep"


def cancel_order(
    order_id: str,
    *,
    money_already_refunded: bool = False,
    reason: str = "",
) -> OrderCancelResult:
    """Anuluj zamowienie: status, Allegro CANCELLED, korekta, opcjonalnie refund i stan."""
    reason = (reason or "").strip() or "Anulowanie zamowienia"

    with get_session() as db:
        lock_order(db, order_id)
        order = db.query(Order).filter(Order.order_id == order_id).first()
        if not order:
            return OrderCancelResult("Nie znaleziono zamowienia", "error", not_found=True)

        current = _current_order_status(db, order_id)
        if current == "anulowano":
            return OrderCancelResult("Zamowienie jest juz anulowane", "warning")
        if not can_cancel_order(current):
            return OrderCancelResult(
                f"Anulowanie niedostepne w statusie „{current}” "
                f"(dozwolone do spakowano / blad_druku)",
                "error",
            )

        refund_message = ""
        if not money_already_refunded:
            ok, refund_message = process_cancel_refund(order, reason)
            if not ok:
                return OrderCancelResult(refund_message, "error")

        notes = reason
        if money_already_refunded:
            notes = f"{reason} (pieniadze juz zwrocone)"
        elif refund_message:
            notes = f"{reason}; zwrot: {refund_message}"

        # Anuluje osoba przy karcie zamowienia, alert nie jest jej potrzebny.
        restored = mark_cancelled(db, order, notes=notes, alert=False)

        platform = order.platform
        external_order_id = order.external_order_id
        has_invoice = bool(order.wfirma_invoice_id)
        if has_invoice:
            # W tej samej transakcji co anulowanie: nieudana korekta czeka na ponowienie.
            queue_correction(db, order, CORRECTION_FULL, reason=reason, include_delivery=True)

    allegro_ok = True
    allegro_error: Optional[str] = None
    if platform == "allegro" and external_order_id:
        try:
            from ..allegro_api.fulfillment import update_fulfillment_status

            update_fulfillment_status(external_order_id, "CANCELLED")
        except Exception as exc:
            allegro_ok = False
            allegro_error = str(exc)
            logger.warning(
                "Nie udalo sie ustawic CANCELLED na Allegro dla %s: %s",
                order_id,
                exc,
            )

    correction_number = None
    correction_errors: list[str] = []
    if has_invoice:
        try:
            from .invoice_service import generate_correction_invoice

            correction = generate_correction_invoice(
                order_id=order_id,
                reason=reason,
                return_id=None,
                include_delivery=True,
            )
            if correction.get("success"):
                correction_number = correction.get("invoice_number")
            else:
                correction_errors = list(correction.get("errors") or [])
        except Exception as exc:
            logger.error("Blad korekty przy anulowaniu %s: %s", order_id, exc)
            correction_errors = [str(exc)]

    parts = ["Zamowienie anulowane"]
    if money_already_refunded:
        parts.append("pominięto zwrot (pieniądze już zwrócone)")
    elif refund_message:
        parts.append(f"zwrot: {refund_message}")
    if restored:
        parts.append(f"przywrócono stan: {', '.join(restored)}")
    if correction_number:
        parts.append(f"korekta: {correction_number}")
    elif correction_errors:
        parts.append("uwaga: nie udało się wystawić korekty, system ponowi próbę")
    if not allegro_ok:
        parts.append(f"Allegro CANCELLED nieudane: {allegro_error}")

    category = "success" if allegro_ok or platform != "allegro" else "warning"
    return OrderCancelResult(
        ". ".join(parts) + ".",
        category,
        details={
            "restored": restored,
            "correction_number": correction_number,
            "correction_errors": correction_errors,
            "allegro_ok": allegro_ok,
            "allegro_error": allegro_error,
            "money_already_refunded": money_already_refunded,
        },
    )


__all__ = [
    "CANCEL_ALLOWED_STATUSES",
    "OrderCancelResult",
    "apply_external_status",
    "can_cancel_order",
    "cancel_order",
    "lock_order",
    "mark_cancelled",
    "process_cancel_refund",
]
