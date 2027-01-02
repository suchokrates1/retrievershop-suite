"""Obsluga kwalifikacji i przetwarzania zwrotow pieniedzy."""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
from .. import allegro_api
from ..db import get_session
from ..domain.order_platform import is_woo_order
from ..domain.returns import (
    RETURN_STATUS_CANCELLED,
    RETURN_STATUS_COMPLETED,
    RETURN_STATUS_DELIVERED,
    RETURN_STATUS_IN_TRANSIT,
    RETURN_STATUS_NOT_COLLECTED,
)
from ..models.invoices import CORRECTION_RETURN
from ..models.orders import Order
from ..models.returns import Return, ReturnStatusLog
from ..settings_store import settings_store
from .invoice_corrections import correction_summary, queue_correction
from .return_core import (
    add_return_status_log,
    find_return,
    promote_never_shipped_return_to_delivered,
)

logger = logging.getLogger(__name__)

COD_PENDING_NOTE = (
    "Pobranie niezaksiegowane przez Allegro — zwrot API zablokowany do wplywu srodkow na konto Allegro"
)
COD_PENDING_MESSAGE = (
    "Pobranie nie zostalo jeszcze zaksiegowane przez Allegro. "
    "Zwrot przez API Allegro jest zablokowany — uzyj zwrotu przelewem bankowym."
)
PKO_IPKO_URL = "https://www.ipko.pl/"
_IBAN_RE = re.compile(r"^PL\d{26}$")


def _is_woo_return(return_record: Return) -> bool:
    if getattr(return_record, "woo_withdrawal_id", None):
        return True
    carrier = (return_record.return_carrier or "").upper()
    return carrier == "WOO"


def _is_manual_return(return_record: Return) -> bool:
    if _is_woo_return(return_record):
        return False
    return not return_record.allegro_return_id


def _is_cod_order(order: Order) -> bool:
    method = (order.payment_method or "").lower()
    return bool(order.payment_method_cod) or ("pobranie" in method)


def _normalize_iban(value: str) -> str:
    cleaned = re.sub(r"\s+", "", (value or "")).upper()
    if cleaned.isdigit() and len(cleaned) == 26:
        cleaned = f"PL{cleaned}"
    return cleaned


def _parse_amount(value: Any) -> Optional[Decimal]:
    try:
        amount = Decimal(str(value).replace(",", ".")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (InvalidOperation, TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    return amount


def _money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _return_items(return_record: Return) -> List[Dict[str, Any]]:
    return json.loads(return_record.items_json or "[]")


def _items_amount(order: Order, return_record: Return) -> Optional[Decimal]:
    """Wartosc zwracanych produktow, bez dostawy.

    Zwrot bez listy pozycji obejmuje cale zamowienie. ``None``: ktorejs pozycji nie
    da sie wycenic, a tego nie wolno zamienic na "oddaj wszystko".
    """
    items = _return_items(return_record)
    if not items:
        return max(_money(order.payment_done) - _money(order.delivery_price), Decimal("0"))
    prices = {
        (product.name or "").strip().lower(): product.price_brutto
        for product in order.products
        if product.price_brutto
    }
    total = Decimal("0")
    for item in items:
        price = (
            (item.get("price") or {}).get("amount")
            or item.get("price_brutto")
            or prices.get((item.get("name") or "").strip().lower())
        )
        if not price:
            return None
        total += _money(price) * int(item.get("quantity") or 1)
    return total


def _is_partial(order: Order, return_record: Return) -> bool:
    returned = sum(int(item.get("quantity") or 1) for item in _return_items(return_record))
    return 0 < returned < sum(product.quantity or 0 for product in order.products)


def _delivery_to_refund(db, order: Order, return_record: Return) -> Decimal:
    """Koszt dostawy, ktory mozna jeszcze oddac (raz na zamowienie)."""
    if _delivery_already_refunded(db, return_record):
        return Decimal("0.00")
    return _money(order.delivery_price)


def _delivery_already_refunded(db, return_record: Return) -> bool:
    return (
        db.query(Return.id)
        .filter(
            Return.order_id == return_record.order_id,
            Return.id != return_record.id,
            Return.refunded_delivery.is_(True),
        )
        .first()
        is not None
    )


def _build_bank_transfer_title(order: Order, return_record: Return) -> str:
    ref = ""
    if return_record.notes and "ref:" in return_record.notes.lower():
        ref = return_record.notes.split("ref:")[-1].strip().rstrip(")")
    if not ref:
        ref = order.external_order_id or order.order_id
    return f"Zwrot zamowienia {ref}"[:140]


def _fetch_allegro_return_data(
    access_token: Optional[str],
    return_record: Return,
) -> Optional[Dict[str, Any]]:
    if not access_token or not return_record.allegro_return_id:
        return None
    data, error = allegro_api.get_customer_return(access_token, return_record.allegro_return_id)
    if error:
        logger.warning(
            "Nie mozna pobrac zwrotu Allegro %s: %s",
            return_record.allegro_return_id,
            error,
        )
        return None
    return data


def _build_bank_transfer_details(
    order: Order,
    return_record: Return,
    *,
    delivery: Decimal,
    allegro_return_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    bank = allegro_api.extract_return_bank_account(allegro_return_data) or {}
    items_amount = _items_amount(order, return_record) or Decimal("0")
    # Nieznana cena: kwote wpisuje czlowiek, nie podpowiadamy samej dostawy.
    total = items_amount + delivery if items_amount else Decimal("0")
    return _with_transfer_amount({
        "bank_transfer_available": True,
        "iban": bank.get("iban") or "",
        "account_number": bank.get("account_number") or "",
        "recipient": bank.get("owner") or (order.customer_name or ""),
        "total_amount": float(total),
        "items_amount": float(items_amount),
        "delivery_amount": float(delivery),
        "is_partial": _is_partial(order, return_record),
        "currency": order.currency or "PLN",
        "title": _build_bank_transfer_title(order, return_record),
        "bank_url": PKO_IPKO_URL,
        "bank_url_label": "Otworz iPKO (PKO BP)",
        "suggested_reason": "Zwrot pobrania przelewem bankowym",
    })


def _with_transfer_amount(details: Dict[str, Any]) -> Dict[str, Any]:
    details["amount"] = details["total_amount"]
    details["clipboard_text"] = _transfer_text(
        details["recipient"], details["iban"], details["amount"], details["title"]
    )
    return details


def _transfer_text(recipient: str, iban: str, amount: Any, title: str) -> str:
    # PKO nie udostepnia linku z wypelnionym formularzem, zostaje schowek.
    return f"Odbiorca: {recipient}\nIBAN: {iban}\nKwota: {amount:.2f} PLN\nTytul: {title}"


def _cod_pending_details(settlement_details: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    details = {
        "cod_settlement_pending": True,
        "allegro_status": "COD_PENDING_SETTLEMENT",
    }
    if settlement_details:
        details.update(settlement_details)
    return details


def _check_cod_settlement(
    access_token: str,
    order: Order,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Zwraca (pending_message, pending_details) gdy pobranie nie jest jeszcze zaksiegowane."""
    if not _is_cod_order(order) or not order.external_order_id:
        return None, None

    checkout_data, cf_error = allegro_api.get_checkout_form(access_token, order.external_order_id)
    if cf_error:
        return f"Blad pobierania danych platnosci: {cf_error}", None

    settlement_status, settlement_details = allegro_api.get_cod_settlement_status(
        access_token,
        checkout_data,
    )
    if settlement_status == "pending":
        return COD_PENDING_MESSAGE, _cod_pending_details(settlement_details)
    return None, None


def _log_cod_pending_once(db, return_record: Return) -> None:
    existing = (
        db.query(ReturnStatusLog)
        .filter(
            ReturnStatusLog.return_id == return_record.id,
            ReturnStatusLog.notes == COD_PENDING_NOTE,
        )
        .first()
    )
    if existing:
        return
    add_return_status_log(db, return_record.id, return_record.status, COD_PENDING_NOTE)
    db.commit()


def _is_stock_restored_refund_override(return_record: Return) -> bool:
    return bool(
        return_record.stock_restored
        and return_record.status in {
            RETURN_STATUS_DELIVERED,
            RETURN_STATUS_NOT_COLLECTED,
            RETURN_STATUS_COMPLETED,
        }
    )


def _resolve_return_items(
    return_record: Return,
    allegro_return_data: Optional[Dict[str, Any]] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Zwroc pozycje faktycznie objete zwrotem (Allegro API ma pierwszenstwo)."""
    if allegro_return_data and allegro_return_data.get("items"):
        return allegro_return_data["items"]

    try:
        parsed = json.loads(return_record.items_json or "[]")
    except json.JSONDecodeError:
        parsed = []

    return parsed or None


def _allegro_refund_details(
    db,
    return_record: Return,
    order_external_id: str,
    access_token: str,
    allegro_return_data: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Kwoty i pozycje zwrotu przez Allegro. To samo widzi okno i dostaje Allegro."""
    return_items = _resolve_return_items(return_record, allegro_return_data)
    checkout_data, cf_error = allegro_api.get_checkout_form(access_token, order_external_id)
    if cf_error:
        return None, f"Blad pobierania danych z Allegro: {cf_error}"
    if return_items:
        details, error = allegro_api.build_partial_refund_details(return_items, checkout_data)
        if error:
            return None, error
    else:
        details = allegro_api.build_checkout_refund_details(checkout_data)
    if _delivery_already_refunded(db, return_record):
        details["delivery_amount"] = 0.0
        details["total_amount"] = details["items_amount"]
    return details, None


WOO_MISSING_PRICE_MESSAGE = (
    "Pozycja zwrotu nie ma ceny (nie pasuje do zamowienia) - "
    "zwrot kwoty zrob recznie w panelu sklepu"
)


def _build_woo_refund_eligibility_details(
    order: Order,
    return_record: Return,
    *,
    bank_transfer: Dict[str, Any],
) -> Tuple[bool, str, Dict[str, Any]]:
    from ..woocommerce_api.payments import classify_woo_payment_method

    kind = classify_woo_payment_method(order.payment_method)
    is_cod = _is_cod_order(order) or kind == "cod"
    details: Dict[str, Any] = {
        **bank_transfer,
        "platform": "woocommerce",
        "refund_channel": "bank" if is_cod else "woo",
        "allegro_status": "WOO_COD" if is_cod else "WOO_READY",
        "items": [],
        "returned_items": [],
        "woo_withdrawal_id": getattr(return_record, "woo_withdrawal_id", None),
    }
    if is_cod:
        details["cod_settlement_pending"] = False
        return (
            False,
            "Zamowienie Woo za pobraniem — uzyj zwrotu przelewem bankowym",
            details,
        )
    if _items_amount(order, return_record) is None:
        return False, WOO_MISSING_PRICE_MESSAGE, details
    return True, "Zwrot gotowy do realizacji: WooCommerce", details


@dataclass(frozen=True)
class _Refund:
    """Wykonany zwrot pieniedzy."""

    amount: Decimal
    includes_delivery: bool
    note: str
    message: str
    reason: str


class _RefundRefused(Exception):
    """Zwrotu nie wykonano; tekst jest dla osoby przy karcie zamowienia."""


def _includes_delivery(amount: Decimal, items: Decimal, delivery: Decimal, asked: bool) -> bool:
    """Czy kwota zawiera dostawe. Powtorzone polecenie oddaje kwote z pierwszej proby."""
    if delivery <= 0:
        return False
    if amount == items + delivery:
        return True
    return asked and amount != items


def _check_amount(shown: Any, amount: Decimal) -> None:
    """Nie wysylaj innej kwoty niz ta, ktora osoba potwierdzila w oknie."""
    if shown not in (None, "") and _parse_amount(shown) != amount:
        raise _RefundRefused(
            f"Kwota zmienila sie z {shown} na {amount} PLN. Otworz okno zwrotu jeszcze raz"
        )


def refund_marker(return_id: int) -> str:
    """Dopisek w powodzie zwrotu w sklepie, po ktorym poznajemy swoje polecenie."""
    return f"(zwrot {return_id})"


def _refund_in_woo(
    db, order: Order, return_record: Return, *, with_delivery: bool, reason: str, shown_amount: Any
) -> _Refund:
    from ..woocommerce_api.payments import classify_woo_payment_method
    from ..woocommerce_api.refunds import create_order_refund, list_order_refunds

    if _is_cod_order(order) or classify_woo_payment_method(order.payment_method) == "cod":
        raise _RefundRefused("Zamowienie Woo COD — uzyj zwrotu przelewem bankowym")
    items = _items_amount(order, return_record)
    if items is None:
        raise _RefundRefused(WOO_MISSING_PRICE_MESSAGE)
    delivery = _delivery_to_refund(db, order, return_record)
    amount = items + delivery if with_delivery else items

    # Sklep nie zna klucza powtorzenia: po przerwanej probie szukamy jej po znaczniku.
    woo_id = order.external_order_id
    marker = refund_marker(return_record.id)
    reason = reason or "Zwrot produktow (Woo)"
    try:
        earlier = [
            row for row in list_order_refunds(woo_id) if marker in str(row.get("reason") or "")
        ]
    except Exception as exc:
        raise _RefundRefused(f"Nie sprawdzono zwrotow w sklepie: {exc}") from exc
    if earlier:
        refund_id = earlier[0].get("id")
        amount = abs(_money(earlier[0].get("amount")))
    else:
        _check_amount(shown_amount, amount)
        result = create_order_refund(
            woo_id, amount=amount, reason=f"{reason} {marker}", api_refund=True
        )
        if not result.get("success"):
            raise _RefundRefused(result.get("error") or "Blad zwrotu Woo")
        refund_id = result.get("refund_id")
    return _Refund(
        amount=amount,
        includes_delivery=_includes_delivery(amount, items, delivery, with_delivery),
        note=f"Zwrot pieniedzy przez Woo REST (refund_id={refund_id}). {reason}",
        message=f"Zwrot Woo zainicjowany (refund #{refund_id}, {amount} PLN).",
        reason=reason,
    )


def _refund_in_allegro(
    db, order: Order, return_record: Return, *, with_delivery: bool, reason: str, shown_amount: Any
) -> _Refund:
    access_token = settings_store.settings.ALLEGRO_ACCESS_TOKEN
    if not access_token:
        raise _RefundRefused("Brak tokenu Allegro - zaloguj sie do Allegro")

    pending_message, _details = _check_cod_settlement(access_token, order)
    if pending_message:
        _log_cod_pending_once(db, return_record)
        raise _RefundRefused(pending_message)

    restored = _is_stock_restored_refund_override(return_record)
    if not reason:
        if return_record.status == RETURN_STATUS_NOT_COLLECTED:
            reason = "Nie odebrano przesylki"
        elif restored:
            reason = "Zwrot potwierdzony po przywroceniu stanu"
        elif _is_manual_return(return_record):
            reason = "Ręczny zwrot poza Allegro"

    allegro_return_data = None
    if return_record.allegro_return_id and not restored:
        allegro_return_data, error = allegro_api.get_customer_return(
            access_token, return_record.allegro_return_id
        )
        if error:
            raise _RefundRefused(f"Blad pobierania danych zwrotu z Allegro: {error}")

    details, error = _allegro_refund_details(
        db, return_record, order.external_order_id, access_token, allegro_return_data
    )
    if error:
        raise _RefundRefused(error)
    items = _money(details["items_amount"])
    delivery = _money(details["delivery_amount"])
    with_delivery = with_delivery and delivery > 0
    amount = items + delivery if with_delivery else items
    _check_amount(shown_amount, amount)

    success, message, response = allegro_api.initiate_refund(
        access_token=access_token,
        return_id=None if restored else return_record.allegro_return_id,
        order_external_id=order.external_order_id,
        line_items=details["line_items"],
        delivery_cost_covered=with_delivery,
        reason=reason,
        # Stale id: drugie klikniecie nie zwraca pieniedzy drugi raz.
        command_id=str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"retrievershop:return:{return_record.id}")
        ),
    )
    if not success:
        if allegro_api.is_cod_not_paid_error(message):
            message = COD_PENDING_MESSAGE
            _log_cod_pending_once(db, return_record)
        raise _RefundRefused(message)
    amount = _parse_amount(((response or {}).get("totalValue") or {}).get("amount")) or amount
    return _Refund(
        amount=amount,
        includes_delivery=_includes_delivery(amount, items, delivery, with_delivery),
        note=f"Zwrot pieniedzy zainicjowany przez Allegro API. {reason or ''}",
        message=message,
        reason=reason or "Zwrot produktow",
    )


def _settle(db, order: Order, return_record: Return, refund: _Refund) -> None:
    """Zapisz zwrot razem z korekta do wystawienia, w jednej transakcji."""
    return_record.status = RETURN_STATUS_COMPLETED
    return_record.refund_processed = True
    return_record.refunded_amount = refund.amount
    return_record.refunded_delivery = refund.includes_delivery
    add_return_status_log(db, return_record.id, RETURN_STATUS_COMPLETED, refund.note)
    queue_correction(
        db,
        order,
        CORRECTION_RETURN,
        reason=refund.reason,
        return_id=return_record.id,
        include_delivery=refund.includes_delivery,
    )


def _issue_correction(order_id: str, return_id: int, refund: _Refund) -> dict:
    """Wystaw korekte od razu. Nieudana zostaje w kolejce."""
    from .invoice_service import generate_correction_invoice

    try:
        correction = generate_correction_invoice(
            order_id=order_id,
            reason=refund.reason,
            return_id=return_id,
            include_delivery=refund.includes_delivery,
        )
    except Exception as exc:
        logger.exception("Blad korekty po zwrocie dla %s", order_id)
        correction = {"success": False, "errors": [str(exc)]}
    if correction["errors"]:
        logger.warning("Korekta po zwrocie dla %s: %s", order_id, correction["errors"])
    return correction


_REFUNDABLE_STATUSES = (
    RETURN_STATUS_DELIVERED,
    RETURN_STATUS_IN_TRANSIT,
    RETURN_STATUS_NOT_COLLECTED,
    RETURN_STATUS_COMPLETED,
)


def _status_problem(return_record: Return) -> Optional[str]:
    if return_record.refund_processed:
        return "Zwrot pieniedzy juz zostal przetworzony"
    if return_record.status not in _REFUNDABLE_STATUSES:
        return (
            "Zwrot musi byc w statusie 'delivered', 'in_transit', 'not_collected' lub 'completed'. "
            f"Aktualny status: {return_record.status}"
        )
    return None


def process_refund(
    order_id: str,
    delivery_cost_covered: bool = True,
    reason: str = None,
    *,
    return_id: Optional[int] = None,
    shown_amount: Any = None,
) -> Tuple[bool, str]:
    """Zwroc pieniadze za jeden zwrot. Powtorzenie nie zwraca ich drugi raz.

    ``shown_amount``: kwota, ktora osoba potwierdzila w oknie.
    """
    with get_session() as db:
        return_record = find_return(db, order_id, return_id, lock=True)
        if not return_record:
            return False, f"Nie znaleziono zwrotu dla zamowienia {order_id}"
        promote_never_shipped_return_to_delivered(db, return_record)
        problem = _status_problem(return_record)
        if problem:
            return False, problem

        order = db.get(Order, order_id)
        if not order or not order.external_order_id:
            return False, "Brak external_order_id zamowienia - nie mozna zrealizowac zwrotu"

        in_woo = is_woo_order(order) or _is_woo_return(return_record)
        try:
            refund = (_refund_in_woo if in_woo else _refund_in_allegro)(
                db,
                order,
                return_record,
                with_delivery=delivery_cost_covered,
                reason=reason,
                shown_amount=shown_amount,
            )
        except _RefundRefused as refused:
            logger.error("Blad zwrotu pieniedzy dla zamowienia %s: %s", order_id, refused)
            return False, str(refused)
        _settle(db, order, return_record, refund)
        return_id = return_record.id

    correction = _issue_correction(order_id, return_id, refund)
    return True, f"{refund.message} {correction_summary(correction)}".strip()


def check_refund_eligibility(
    order_id: str, return_id: Optional[int] = None
) -> Tuple[bool, str, Optional[Dict]]:
    """Sprawdz, czy zamowienie kwalifikuje sie do zwrotu pieniedzy."""
    with get_session() as db:
        return_record = find_return(db, order_id, return_id)

        if not return_record:
            return False, "Brak zwrotu dla tego zamowienia", None

        if return_record.refund_processed:
            return False, "Zwrot pieniedzy juz zostal przetworzony", None

        if return_record.status == RETURN_STATUS_CANCELLED:
            return False, "Zwrot zostal anulowany", None

        promote_never_shipped_return_to_delivered(db, return_record)

        problem = _status_problem(return_record)
        if problem:
            return False, problem, None

        access_token = settings_store.settings.ALLEGRO_ACCESS_TOKEN
        order_record = db.query(Order).filter(Order.order_id == order_id).first()
        if not order_record:
            return False, "Nie znaleziono zamowienia", None

        allegro_return_data = None
        if not (is_woo_order(order_record) or _is_woo_return(return_record)):
            allegro_return_data = _fetch_allegro_return_data(access_token, return_record)

        bank_transfer = _build_bank_transfer_details(
            order_record,
            return_record,
            delivery=_delivery_to_refund(db, order_record, return_record),
            allegro_return_data=allegro_return_data,
        )

        if is_woo_order(order_record) or _is_woo_return(return_record):
            return _build_woo_refund_eligibility_details(
                order_record,
                return_record,
                bank_transfer=bank_transfer,
            )

        if not access_token:
            return False, "Brak tokenu Allegro — dostepny zwrot przelewem", bank_transfer

        pending_message, pending_details = _check_cod_settlement(access_token, order_record)
        if pending_message:
            details = pending_details or {}
            details.update(bank_transfer)
            return False, pending_message, details

        if _is_manual_return(return_record) or _is_stock_restored_refund_override(return_record):
            if return_record.status == RETURN_STATUS_NOT_COLLECTED:
                allegro_status = "NOT_COLLECTED"
                message = "Zwrot gotowy do realizacji: nie odebrano przesylki"
            elif _is_manual_return(return_record):
                allegro_status = "MANUAL_RETURN"
                message = "Zwrot gotowy do realizacji: ręczny zwrot"
            else:
                allegro_status = "STOCK_RESTORED"
                message = "Zwrot gotowy do realizacji: potwierdzono zwrot przez przywrocenie stanu"
            return _allegro_eligibility(
                db, order_record, return_record, access_token, bank_transfer,
                allegro_status=allegro_status, message=message,
            )

        if not return_record.allegro_return_id:
            return False, "Brak ID zwrotu Allegro — dostepny zwrot przelewem", bank_transfer

        if not allegro_return_data:
            return_data, error = allegro_api.get_customer_return(
                access_token, return_record.allegro_return_id
            )
            if error:
                return False, f"Blad pobierania danych z Allegro: {error}", bank_transfer
            allegro_return_data = return_data

        can_refund, validation_msg = allegro_api.validate_return_for_refund(allegro_return_data)
        if not can_refund:
            details = dict(bank_transfer)
            details["allegro_status"] = allegro_return_data.get("status")
            details["allegro_refund_blocked"] = True
            return False, f"{validation_msg} — uzyj zwrotu przelewem", details

        return _allegro_eligibility(
            db, order_record, return_record, access_token, bank_transfer,
            allegro_status=allegro_return_data.get("status"),
            message=validation_msg,
            allegro_return_data=allegro_return_data,
        )


def _allegro_eligibility(
    db,
    order: Order,
    return_record: Return,
    access_token: str,
    bank_transfer: Dict[str, Any],
    *,
    allegro_status: str,
    message: str,
    allegro_return_data: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    details, error = _allegro_refund_details(
        db, return_record, order.external_order_id, access_token, allegro_return_data
    )
    if error:
        return False, error, bank_transfer
    return True, message, _with_transfer_amount({
        **bank_transfer,
        **details,
        "allegro_status": allegro_status,
        "allegro_return_id": return_record.allegro_return_id,
    })


def process_bank_transfer_refund(
    order_id: str,
    *,
    iban: str,
    recipient: str,
    amount: Any,
    title: str = "",
    reason: str = "",
    delivery_cost_covered: bool = True,
    already_sent: bool = True,
    return_id: Optional[int] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Oznacz zwrot przelewem bankowym i wystaw korekte (bez Allegro Payments API)."""
    normalized_iban = _normalize_iban(iban)
    if not _IBAN_RE.match(normalized_iban):
        return False, "Nieprawidlowy IBAN (oczekiwany format PL + 26 cyfr)", None

    recipient_name = (recipient or "").strip()
    if len(recipient_name) < 2:
        return False, "Podaj imie i nazwisko / nazwe odbiorcy przelewu", None

    parsed_amount = _parse_amount(amount)
    if parsed_amount is None:
        return False, "Podaj poprawna kwote przelewu", None

    with get_session() as db:
        return_record = find_return(db, order_id, return_id, lock=True)
        if not return_record:
            return False, f"Nie znaleziono zwrotu dla zamowienia {order_id}", None
        problem = _status_problem(return_record)
        if problem:
            return False, problem, None
        order_record = db.get(Order, order_id)
        if not order_record:
            return False, "Nie znaleziono zamowienia", None

        transfer_title = (title or "").strip() or _build_bank_transfer_title(
            order_record, return_record
        )
        effective_reason = (reason or "").strip() or (
            "Zwrot pobrania przelewem bankowym (oznaczono w systemie)"
            if already_sent
            else "Zwrot pobrania przelewem bankowym"
        )
        refund = _Refund(
            amount=parsed_amount,
            includes_delivery=(
                delivery_cost_covered and _delivery_to_refund(db, order_record, return_record) > 0
            ),
            note=(
                f"Zwrot przelewem bankowym: {parsed_amount:.2f} PLN → {recipient_name} "
                f"({normalized_iban}), tytul: {transfer_title}. {effective_reason}"
            ),
            message=(
                f"Oznaczono zwrot przelewem ({parsed_amount:.2f} PLN). "
                f"Dane: {recipient_name}, {normalized_iban}."
            ),
            reason=effective_reason,
        )
        _settle(db, order_record, return_record, refund)
        return_id = return_record.id
        transfer_payload = {
            "iban": normalized_iban,
            "recipient": recipient_name,
            "amount": float(parsed_amount),
            "currency": order_record.currency or "PLN",
            "title": transfer_title,
            "bank_url": PKO_IPKO_URL,
            "clipboard_text": _transfer_text(
                recipient_name, normalized_iban, parsed_amount, transfer_title
            ),
        }

    correction = _issue_correction(order_id, return_id, refund)
    if correction["success"]:
        transfer_payload["correction_number"] = correction["invoice_number"]
    if correction["errors"]:
        transfer_payload["correction_errors"] = correction["errors"]
    message = f"{refund.message} {correction_summary(correction)}".strip()
    return True, message, transfer_payload


__all__ = [
    "check_refund_eligibility",
    "process_bank_transfer_refund",
    "process_refund",
]