"""
Orkiestracja faktur: wFirma + Allegro + email.

Pelny przeplywy:
1. Utworz kontrahenta w wFirma (find_or_create)
2. Wystaw fakture VAT w wFirma
3. Pobierz PDF faktury
4. Upload PDF do zamowienia Allegro
5. Wyslij email do klienta z PDF w zalaczniku
6. Zapisz dane faktury w bazie (wfirma_invoice_id, wfirma_invoice_number)
"""
import json
import logging
from typing import Optional

from sqlalchemy import text

from ..db import get_session
from ..domain.order_platform import is_allegro_order
from ..models.orders import Order
from ..notifications.alerts import send_critical_alert
from .agent_state import read_state, write_state
from .invoice_corrections import (
    generate_correction_invoice,
    generate_variant_correction_invoice,
    pdf_filename,
)
from .invoice_once import create_document_once, pending_key
from .notification_delivery import _mark_email_sent, _was_email_sent

logger = logging.getLogger(__name__)

_EMAIL_PENDING = "invoice_email:"
MAX_EMAIL_ATTEMPTS = 24


class _InvoiceRefused(Exception):
    """Powod, dla ktorego faktura nie powstala; pokazujemy go w panelu."""


def _invoice_items(order: Order) -> list[dict]:
    lines = [
        (product.name or "Produkt", product.quantity or 1, float(product.price_brutto or 0))
        for product in order.products
    ]
    lines = [line for line in lines if line[2] > 0]
    if not lines:
        raise _InvoiceRefused("Brak pozycji do zafakturowania")
    if order.delivery_price and order.delivery_price > 0:
        delivery = f"Dostawa: {order.delivery_method or 'przesylka'}"
        lines.append((delivery, 1, float(order.delivery_price)))
    return [
        {"name": name, "unit": "szt.", "count": count, "price": price, "vat": "zw"}
        for name, count, price in lines
    ]


def _invoice_address(order: Order) -> dict:
    name = order.invoice_company or order.invoice_fullname or order.customer_name
    if not name:
        raise _InvoiceRefused("Brak danych kontrahenta (nazwa/firma)")
    country = (order.invoice_country or "").strip()
    return {
        "name": name,
        "street": order.invoice_address or order.delivery_address or "",
        "zip": order.invoice_postcode or order.delivery_postcode or "",
        "city": order.invoice_city or order.delivery_city or "",
        "country": country if len(country) == 2 and country.isalpha() else "PL",
    }


def _invoice_buyer(client, order: Order, address: dict) -> dict:
    """Firma dostaje kontrahenta w wFirma, osoba prywatna dane na samej fakturze."""
    from ..wfirma_api import find_or_create_contractor

    nip = (order.invoice_nip or "").strip()
    if not nip:
        logger.info("Faktura imienna dla %s", order.order_id)
        return {"contractor_id": None, "contractor_data": address}
    try:
        contractor_id = find_or_create_contractor(
            client,
            name=address["name"],
            street=address["street"],
            zip_code=address["zip"],
            city=address["city"],
            country=address["country"],
            nip=nip,
            email=order.email or None,
            phone=order.phone or None,
        )
    except Exception as exc:
        logger.error("Blad tworzenia kontrahenta dla %s: %s", order.order_id, exc, exc_info=True)
        raise _InvoiceRefused(f"Blad tworzenia kontrahenta wFirma: {exc}") from exc
    return {"contractor_id": contractor_id, "contractor_data": None}


def _issue_invoice(db, order_id: str) -> str:
    """Wystaw fakture i zapisz jej numer. Zwraca numer."""
    from ..wfirma_api import WFirmaClient, create_invoice
    from ..wfirma_api.invoices import find_document_by_description

    order = db.query(Order).filter(Order.order_id == order_id).with_for_update().first()
    if not order:
        raise _InvoiceRefused(f"Zamowienie {order_id} nie znalezione")
    if order.wfirma_invoice_id:
        raise _InvoiceRefused(
            f"Faktura juz wystawiona: {order.wfirma_invoice_number} (id={order.wfirma_invoice_id})"
        )
    address = _invoice_address(order)
    items = _invoice_items(order)
    try:
        client = WFirmaClient.from_settings()
    except Exception as exc:
        raise _InvoiceRefused(f"Blad inicjalizacji klienta wFirma: {exc}") from exc
    buyer = _invoice_buyer(client, order, address)

    state_key = pending_key(order_id, "invoice")
    description = f"Zamowienie {order_id}"
    try:
        invoice = create_document_once(
            state_key,
            find=lambda: find_document_by_description(client, description),
            create=lambda: create_invoice(
                client,
                **buyer,
                items=items,
                payment_method="transfer",
                invoice_type="bill",
                description=description,
            ),
        )
        invoice_id, invoice_number = invoice["invoice_id"], invoice["invoice_number"]
    except Exception as exc:
        raise _InvoiceRefused(f"Blad wystawienia faktury wFirma: {exc}") from exc

    # Numer zapisujemy od razu: blad PDF albo Allegro nie moze go zgubic.
    order.wfirma_invoice_id = invoice_id
    order.wfirma_invoice_number = invoice_number
    write_state(db, state_key, None)
    write_state(db, _email_key(order_id), json.dumps({"attempts": 0}))
    logger.info(
        "Faktura %s wystawiona dla zamowienia %s (wFirma id=%s)",
        invoice_number, order_id, invoice_id,
    )
    return invoice_number


def generate_and_send_invoice(order_id: str) -> dict:
    """Wystaw fakture do zamowienia i wyslij ja klientowi.

    Zwraca ``{"success": bool, "invoice_number": str | None, "errors": list[str]}``.
    """
    with get_session() as db:
        try:
            invoice_number = _issue_invoice(db, order_id)
        except _InvoiceRefused as refused:
            return {"success": False, "invoice_number": None, "errors": [str(refused)]}
    error = deliver_invoice(order_id)
    return {
        "success": True,
        "invoice_number": invoice_number,
        "errors": [error] if error else [],
    }


def _email_key(order_id: str) -> str:
    return f"{_EMAIL_PENDING}{order_id}"


def deliver_invoice(order_id: str) -> Optional[str]:
    """Wyslij fakture z PDF do klienta i do Allegro. Zwraca blad albo ``None``.

    Bez PDF mail nie wychodzi. Nieudana wysylka zostaje w ``agent_state``
    i ponawia ja ``retry_invoice_emails``.
    """
    from ..allegro_api.invoices import upload_invoice_to_allegro
    from ..wfirma_api import WFirmaClient, download_invoice_pdf
    from .email_service import send_invoice_email

    with get_session() as db:
        order = db.query(Order).filter(Order.order_id == order_id).with_for_update().first()
        state = json.loads(read_state(db, _email_key(order_id)) or "null")
        if state is None or _was_email_sent(order, "invoice"):
            write_state(db, _email_key(order_id), None)
            return None
        number = order.wfirma_invoice_number
        try:
            pdf = download_invoice_pdf(WFirmaClient.from_settings(), order.wfirma_invoice_id)
            if order.external_order_id and is_allegro_order(order) and not state.get("uploaded"):
                try:
                    upload_invoice_to_allegro(
                        checkout_form_id=order.external_order_id, invoice_number=number, pdf_data=pdf
                    )
                    state["uploaded"] = True
                except Exception as exc:
                    # Klient i tak dostaje fakture mailem.
                    logger.warning("Blad uploadu faktury do Allegro dla %s: %s", order_id, exc)
            if not order.email:
                write_state(db, _email_key(order_id), None)
                return "Brak adresu email klienta, faktury nie wyslano"
            delivery = send_invoice_email(order, pdf_data=pdf, pdf_filename=pdf_filename(number))
            error = None if delivery.success else delivery.error or "nieznany blad"
        except Exception as exc:
            error = str(exc)
        if error is None:
            _mark_email_sent(db, order, "invoice", delivery)
            write_state(db, _email_key(order_id), None)
            return None
        state["attempts"] = state.get("attempts", 0) + 1
        if state["attempts"] >= MAX_EMAIL_ATTEMPTS:
            write_state(db, _email_key(order_id), None)
            send_critical_alert("Faktura nie doszla", f"Zamowienie {order_id}, {number}: {error}")
        else:
            write_state(db, _email_key(order_id), json.dumps(state))
    return f"Nie wyslano faktury do klienta: {error}"


def retry_invoice_emails() -> dict[str, int]:
    """Ponow wysylke faktur, ktore wystawiono, ale nie doszly do klienta."""
    with get_session() as db:
        keys = db.execute(
            text("SELECT key FROM agent_state WHERE key LIKE :prefix"),
            {"prefix": f"{_EMAIL_PENDING}%"},
        ).scalars().all()
    stats = {"processed": 0, "success": 0, "errors": 0}
    for key in keys:
        stats["processed"] += 1
        error = deliver_invoice(key.removeprefix(_EMAIL_PENDING))
        stats["errors" if error else "success"] += 1
    return stats


__all__ = [
    "deliver_invoice",
    "generate_and_send_invoice",
    "generate_correction_invoice",
    "generate_variant_correction_invoice",
    "retry_invoice_emails",
]
