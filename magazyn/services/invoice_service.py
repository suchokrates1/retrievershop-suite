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


def generate_and_send_invoice(order_id: str) -> dict:
    """
    Pelny flow wystawienia faktury dla zamowienia.

    Returns
    -------
    dict
        {"success": bool, "invoice_number": str, "errors": list[str]}
    """
    from ..wfirma_api import WFirmaClient, create_invoice, find_or_create_contractor
    from ..wfirma_api.invoices import find_document_by_description

    result = {"success": False, "invoice_number": None, "errors": []}

    with get_session() as db:
        order = (
            db.query(Order)
            .filter(Order.order_id == order_id)
            .with_for_update()
            .first()
        )
        if not order:
            result["errors"].append(f"Zamowienie {order_id} nie znalezione")
            return result

        # Sprawdz czy faktura juz wystawiona
        if order.wfirma_invoice_id:
            result["errors"].append(
                f"Faktura juz wystawiona: {order.wfirma_invoice_number} "
                f"(id={order.wfirma_invoice_id})"
            )
            return result

        # Przygotuj dane kontrahenta
        contractor_name = (
            order.invoice_company
            or order.invoice_fullname
            or order.customer_name
            or ""
        )
        if not contractor_name:
            result["errors"].append("Brak danych kontrahenta (nazwa/firma)")
            return result

        # Przygotuj pozycje faktury
        items = []
        for op in order.products:
            price = float(op.price_brutto) if op.price_brutto else 0
            if price <= 0:
                continue
            items.append({
                "name": op.name or "Produkt",
                "unit": "szt.",
                "count": op.quantity or 1,
                "price": price,
                "vat": "zw",
            })

        if not items:
            result["errors"].append("Brak pozycji do zafakturowania")
            return result

        # Dodaj koszt dostawy jesli > 0
        delivery_price = float(order.delivery_price or 0)
        if delivery_price > 0:
            items.append({
                "name": f"Dostawa: {order.delivery_method or 'przesylka'}",
                "unit": "szt.",
                "count": 1,
                "price": delivery_price,
                "vat": "zw",
            })

        try:
            client = WFirmaClient.from_settings()
        except Exception as exc:
            result["errors"].append(f"Blad inicjalizacji klienta wFirma: {exc}")
            return result

        # 1. Przygotuj dane kontrahenta
        nip = (order.invoice_nip or "").strip()
        is_company = bool(nip)
        contractor_id = None
        contractor_data = None

        # Normalizuj kraj do kodu ISO 2-literowego
        raw_country = (order.invoice_country or "").strip()
        country = raw_country if len(raw_country) == 2 and raw_country.isalpha() else "PL"

        if is_company:
            # Firma - tworzymy/szukamy kontrahenta w wFirma
            try:
                contractor_id = find_or_create_contractor(
                    client,
                    name=contractor_name,
                    street=order.invoice_address or order.delivery_address or "",
                    zip_code=order.invoice_postcode or order.delivery_postcode or "",
                    city=order.invoice_city or order.delivery_city or "",
                    country=country,
                    nip=nip,
                    email=order.email or None,
                    phone=order.phone or None,
                )
            except Exception as exc:
                logger.error("Blad tworzenia kontrahenta dla %s: %s", order_id, exc, exc_info=True)
                result["errors"].append(f"Blad tworzenia kontrahenta wFirma: {exc}")
                return result
        else:
            # Osoba fizyczna - dane inline (bez tworzenia kontrahenta)
            contractor_data = {
                "name": contractor_name,
                "street": order.invoice_address or order.delivery_address or "",
                "zip": order.invoice_postcode or order.delivery_postcode or "",
                "city": order.invoice_city or order.delivery_city or "",
                "country": country,
            }
            logger.info("Faktura imienna dla %s: %s", order_id, contractor_name)

        # 2. Wystaw fakture
        try:
            state_key = pending_key(order_id, "invoice")
            description = f"Zamowienie {order_id}"
            inv = create_document_once(
                state_key,
                find=lambda: find_document_by_description(client, description),
                create=lambda: create_invoice(
                    client,
                    contractor_id=contractor_id,
                    contractor_data=contractor_data,
                    items=items,
                    payment_method="transfer",
                    invoice_type="bill",
                    description=description,
                ),
            )
            invoice_id = inv["invoice_id"]
            invoice_number = inv["invoice_number"]
            result["invoice_number"] = invoice_number
        except Exception as exc:
            result["errors"].append(f"Blad wystawienia faktury wFirma: {exc}")
            return result

        # Numer zapisujemy od razu: blad PDF albo Allegro nie moze go zgubic.
        order.wfirma_invoice_id = invoice_id
        order.wfirma_invoice_number = invoice_number
        write_state(db, state_key, None)
        write_state(db, _email_key(order_id), json.dumps({"attempts": 0}))

    result["errors"].extend(filter(None, [deliver_invoice(order_id)]))
    result["success"] = True
    logger.info(
        "Faktura %s wystawiona dla zamowienia %s (wFirma id=%s)",
        invoice_number, order_id, invoice_id,
    )
    return result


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
