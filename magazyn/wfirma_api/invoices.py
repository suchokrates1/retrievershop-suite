"""
Tworzenie faktur VAT w wFirma i pobieranie PDF.

Endpointy:
- POST /invoices/add - tworzenie faktury (w tym korekt)
- GET /invoices/download/{id} - pobieranie PDF
- GET /invoices/find - wyszukiwanie faktur
- GET /invoices/get/{id} - pobranie pelnych danych faktury
"""
import logging
from datetime import date
from typing import Iterable, Optional

from .client import WFirmaClient, WFirmaError, WFirmaUncertainError

logger = logging.getLogger(__name__)


def add_invoice(client: WFirmaClient, invoice_data: dict) -> dict:
    """Wyslij dokument do wFirma i zwroc jego id, numer i sume."""
    result = client.request("invoices/add", data=invoice_data)
    invoices = result.get("invoices") or {}
    # wFirma zwraca dict z numerycznym kluczem lub liste
    if isinstance(invoices, list):
        invoice = invoices[0].get("invoice", {}) if invoices else {}
    else:
        first_key = next((k for k in sorted(invoices) if k != "parameters"), None)
        invoice = invoices[first_key].get("invoice", {}) if first_key else {}
    if not invoice.get("id"):
        raise WFirmaUncertainError("wFirma nie zwrocil danych faktury", details=result)
    return {
        "invoice_id": invoice["id"],
        "invoice_number": invoice.get("fullnumber", ""),
        "total": float(invoice.get("total") or 0),
    }


def create_invoice(
    client: WFirmaClient,
    *,
    contractor_id: Optional[int] = None,
    contractor_data: Optional[dict] = None,
    items: list[dict],
    payment_method: str = "transfer",
    payment_date: Optional[str] = None,
    invoice_date: Optional[str] = None,
    series_id: Optional[int] = None,
    invoice_type: str = "bill",
    description: Optional[str] = None,
) -> dict:
    """
    Utworz fakture/rachunek w wFirma.

    Parameters
    ----------
    client : WFirmaClient
        Klient API.
    contractor_id : int, optional
        ID istniejacego kontrahenta w wFirma.
    contractor_data : dict, optional
        Dane kontrahenta inline (jesli nie ma contractor_id).
        Klucze: name, street, zip, city, nip (opcj.), country (domysl. "PL").
    items : list[dict]
        Pozycje faktury. Kazdy element:
        {"name": str, "unit": str, "count": int/float,
         "price": float (brutto), "vat": str (np. "23", "8", "zw")}
    payment_method : str
        "transfer", "cash", "card". Domyslnie "transfer".
    payment_date : str, optional
        Data platnosci (YYYY-MM-DD). Domyslnie dzisiejsza.
    invoice_date : str, optional
        Data wystawienia (YYYY-MM-DD). Domyslnie dzisiejsza.
    series_id : int, optional
        ID serii numeracji faktur.
    invoice_type : str
        Typ dokumentu: "bill" (rachunek, nie-VAT), "normal" (faktura VAT),
        "proforma". Domyslnie "bill".
    description : str, optional
        Opis na fakturze (np. numer zamowienia).

    Returns
    -------
    dict
        {"invoice_id": int, "invoice_number": str, "total": float}
    """
    today = date.today().isoformat()
    if not payment_date:
        payment_date = today
    if not invoice_date:
        invoice_date = today

    # Buduj dane kontrahenta
    contractor = {}
    if contractor_id:
        contractor["id"] = contractor_id
    elif contractor_data:
        contractor = {
            "name": contractor_data.get("name", ""),
            "street": contractor_data.get("street", ""),
            "zip": contractor_data.get("zip", ""),
            "city": contractor_data.get("city", ""),
            "country": contractor_data.get("country", "PL"),
        }
        nip = contractor_data.get("nip")
        if nip:
            contractor["nip"] = nip

    # Buduj pozycje faktury
    invoice_contents = []
    for item in items:
        invoice_contents.append({
            "invoicecontent": {
                "name": item["name"],
                "unit": item.get("unit", "szt."),
                "count": item.get("count", 1),
                "price": item["price"],
                "vat": str(item.get("vat", "23")),
            }
        })

    invoice = {
        "paymentmethod": payment_method,
        "paymentdate": payment_date,
        "date": invoice_date,
        "type": invoice_type,
        "price_type": "brutto",
        "contractor": contractor,
        "invoicecontents": invoice_contents,
    }
    if description:
        invoice["description"] = description

    invoice_data = {
        "invoices": [{
            "invoice": invoice,
        }]
    }

    if series_id:
        invoice_data["invoices"][0]["invoice"]["series"] = {"id": series_id}

    created = add_invoice(client, invoice_data)
    logger.info(
        "Utworzono fakture wFirma: %s (id=%s, total=%.2f)",
        created["invoice_number"], created["invoice_id"], created["total"],
    )
    return created


def download_invoice_pdf(client: WFirmaClient, invoice_id: int) -> bytes:
    """
    Pobierz PDF faktury z wFirma.

    Parameters
    ----------
    client : WFirmaClient
        Klient API.
    invoice_id : int
        ID faktury w wFirma.

    Returns
    -------
    bytes
        Zawartosc pliku PDF.
    """
    pdf_data = client.download(f"invoices/download/{invoice_id}")

    if not pdf_data or len(pdf_data) < 100:
        raise WFirmaError(
            f"Pobrano pusty lub zbyt maly PDF faktury (id={invoice_id})"
        )

    logger.info("Pobrano PDF faktury wFirma id=%s (%d bajtow)", invoice_id, len(pdf_data))
    return pdf_data


def find_invoice(client: WFirmaClient, invoice_number: str) -> Optional[dict]:
    """
    Wyszukaj fakture po numerze.

    Parameters
    ----------
    client : WFirmaClient
        Klient API.
    invoice_number : str
        Numer faktury (np. "FV 12/03/2026").

    Returns
    -------
    dict or None
        Dane faktury lub None jesli nie znaleziono.
    """
    data = {
        "invoices": {
            "parameters": {
                "conditions": {
                    "condition": {
                        "field": "fullnumber",
                        "operator": "eq",
                        "value": invoice_number,
                    }
                }
            }
        }
    }

    result = client.request("invoices/find", data=data)
    invoices = result.get("invoices", {})

    if not invoices or not any(k != "parameters" for k in invoices):
        return None

    # Pierwszy wynik (klucz "0")
    first_key = next(k for k in sorted(invoices) if k != "parameters")
    return invoices[first_key].get("invoice")


def find_document_by_description(
    client: WFirmaClient,
    description: str,
    *,
    parent_id: Optional[int] = None,
    exclude: Iterable[int] = (),
) -> Optional[dict]:
    """Znajdz dokument po opisie: fakture albo korekte do ``parent_id``.

    ``exclude``: id dokumentow, ktore juz znamy.

    Sluzy do sprawdzenia, czy przerwane wystawienie jednak sie udalo. Wynik,
    ktorego nie da sie jednoznacznie ocenic, konczy sie wyjatkiem: lepiej nie
    wystawic faktury niz wystawic druga.

    Returns
    -------
    dict or None
        Jak ``create_invoice``: invoice_id, invoice_number, total.
    """
    data = {
        "invoices": {
            "parameters": {
                "conditions": {
                    "condition": {
                        "field": "description",
                        "operator": "eq",
                        "value": description,
                    }
                },
                "order": {"desc": "id"},
                "limit": 20,
            }
        }
    }
    invoices = client.request("invoices/find", data=data).get("invoices") or {}
    if isinstance(invoices, list):
        rows = invoices
    else:
        rows = [invoices[key] for key in invoices if key != "parameters"]

    known = {int(document_id) for document_id in exclude}
    for row in rows:
        invoice = row.get("invoice") or {}
        if (invoice.get("description") or "").strip() != description.strip():
            raise WFirmaUncertainError(
                f"Sprawdz w wFirma, czy istnieje dokument z opisem: {description}"
            )
        if int(invoice.get("id") or 0) in known:
            continue
        is_correction = invoice.get("type") == "correction"
        if is_correction != (parent_id is not None):
            continue
        if is_correction:
            parent = (invoice.get("parent") or {}).get("id")
            if not parent:
                raise WFirmaUncertainError(
                    f"Sprawdz w wFirma, czy istnieje korekta z opisem: {description}"
                )
            if int(parent) != int(parent_id):
                continue
        return {
            "invoice_id": invoice.get("id"),
            "invoice_number": invoice.get("fullnumber", ""),
            "total": float(invoice.get("total") or 0),
        }
    return None


def get_invoice(client: WFirmaClient, invoice_id: int) -> dict:
    """
    Pobierz pelne dane faktury (z pozycjami).

    Parameters
    ----------
    client : WFirmaClient
        Klient API.
    invoice_id : int
        ID faktury w wFirma.

    Returns
    -------
    dict
        Dane faktury wraz z invoicecontents.
    """
    result = client.request(f"invoices/get/{invoice_id}")
    invoices = result.get("invoices", {})

    first_key = next((k for k in sorted(invoices) if k != "parameters"), None)
    if first_key is None:
        raise WFirmaError(f"Nie znaleziono faktury id={invoice_id}")

    return invoices[first_key].get("invoice", {})


def _records(data, name: str) -> list[dict]:
    """Lista rekordow z odpowiedzi wFirma (slownik z kluczami "0", "1" albo lista)."""
    data = data or {}
    if isinstance(data, dict):
        keys = sorted((key for key in data if key != "parameters"), key=lambda key: int(key))
        data = [data[key] for key in keys]
    return [row[name] for row in data if row.get(name)]


def _parent_id(content: dict):
    value = content.get("parent_id") or (content.get("parent") or {}).get("id")
    return int(value) if value and int(value) else None


def current_lines(
    client: WFirmaClient, invoice_id: int, correction_ids: list[int]
) -> tuple[dict, list[dict]]:
    """Faktura i jej pozycje po dotychczasowych korektach (wyzerowane maja ilosc 0).

    Kolejna korekta musi wskazywac id pozycji z ostatniej korekty, a pozycje,
    ktorych korekta nie wymienia, zostaja bez zmian.
    """
    original = get_invoice(client, invoice_id)
    lines = [dict(row) for row in _records(original.get("invoicecontents"), "invoicecontent")]
    if not lines:
        raise WFirmaError(f"Faktura id={invoice_id} nie ma pozycji do korekty")
    for correction_id in correction_ids:
        untouched = list(lines)
        correction = get_invoice(client, correction_id)
        for row in _records(correction.get("invoicecontents"), "invoicecontent"):
            parent = _parent_id(row)
            replaced = next(
                (line for line in untouched if int(line["id"]) == parent), None
            ) or next(
                (
                    line for line in untouched
                    if line["name"] == row["name"] and line["price"] == row["price"]
                ),
                None,
            )
            if replaced is None:
                lines.append(dict(row))
                continue
            untouched.remove(replaced)
            lines[lines.index(replaced)] = replaced | row
    return original, lines


def add_correction(
    client: WFirmaClient, original: dict, contents: list[dict], description: str
) -> dict:
    """Wystaw korekte do faktury ``original``. Pozycje niewymienione zostaja bez zmian."""
    if not contents:
        raise WFirmaError("Brak pozycji do korekty")
    original_type = original.get("type", "bill")
    created = add_invoice(client, {
        "invoices": [{
            "invoice": {
                "type": "correction",
                "correction_type": original_type if original_type in ("bill", "normal") else "bill",
                "paymentmethod": "transfer",
                "description": description,
                "schema": "normal",
                "parent": {"id": int(original["id"])},
                "invoicecontents": [{"invoicecontent": content} for content in contents],
            }
        }]
    })
    logger.info(
        "Utworzono korekte wFirma: %s (id=%s, total=%.2f, do faktury id=%s)",
        created["invoice_number"], created["invoice_id"], created["total"], original["id"],
    )
    return created
