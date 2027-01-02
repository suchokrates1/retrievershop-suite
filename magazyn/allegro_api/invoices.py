"""
Wysylanie faktur do zamowien Allegro.

Endpointy:
- POST /order/checkout-forms/{id}/invoices - utworz metadane faktury
- PUT  /order/checkout-forms/{id}/invoices/{invoiceId}/file - upload PDF
"""
import logging
from typing import Optional

from .client import allegro_request

logger = logging.getLogger(__name__)


def upload_invoice_to_allegro(
    checkout_form_id: str,
    invoice_number: str,
    pdf_data: bytes,
    *,
    file_name: Optional[str] = None,
) -> dict:
    """
    Upload faktury PDF do zamowienia Allegro.

    Sklada sie z 2 krokow:
    1. POST /order/checkout-forms/{id}/invoices - rejestracja faktury
    2. PUT  /order/checkout-forms/{id}/invoices/{invoiceId}/file - upload pliku

    Parameters
    ----------
    checkout_form_id : str
        ID zamowienia Allegro (UUID).
    invoice_number : str
        Numer faktury (np. "FV/2025/06/001").
    pdf_data : bytes
        Zawartosc pliku PDF.
    file_name : str, optional
        Nazwa pliku. Domyslnie generowana z numeru faktury.

    Returns
    -------
    dict
        {"invoice_id": str, "invoice_number": str}
    """
    if not pdf_data:
        raise ValueError("Pusty plik PDF")

    if file_name is None:
        safe_number = invoice_number.replace("/", "_").replace("\\", "_")
        file_name = f"{safe_number}.pdf"

    # Krok 1: Zarejestruj fakture
    invoice_id = _create_invoice_metadata(checkout_form_id, invoice_number, file_name)

    # Krok 2: Upload PDF
    _upload_invoice_file(checkout_form_id, invoice_id, pdf_data)

    logger.info(
        "Faktura %s wyslana do zamowienia Allegro %s (invoice_id=%s)",
        invoice_number, checkout_form_id, invoice_id,
    )

    return {
        "invoice_id": invoice_id,
        "invoice_number": invoice_number,
    }


def _create_invoice_metadata(checkout_form_id: str, invoice_number: str, file_name: str) -> str:
    """Krok 1: POST /order/checkout-forms/{id}/invoices."""
    data = allegro_request(
        "POST", f"/order/checkout-forms/{checkout_form_id}/invoices",
        endpoint="order_invoices_create",
        json={"file": {"name": file_name}, "invoiceNumber": invoice_number},
    ).json()
    invoice_id = data.get("id")
    if not invoice_id:
        raise RuntimeError(f"Allegro nie zwrocilo invoice_id: {data}")
    return invoice_id


def _upload_invoice_file(checkout_form_id: str, invoice_id: str, pdf_data: bytes) -> None:
    """Krok 2: PUT /order/checkout-forms/{id}/invoices/{invoiceId}/file."""
    allegro_request(
        "PUT", f"/order/checkout-forms/{checkout_form_id}/invoices/{invoice_id}/file",
        endpoint="order_invoices_upload",
        content_type="application/pdf",
        data=pdf_data,
    )
