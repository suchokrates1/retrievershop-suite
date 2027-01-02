"""Potwierdzenie importu faktury: zapis dostaw i uzupelnienie pustych EAN."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Mapping

from flask import flash, session

from ..db import get_session, record_purchase
from ..domain.invoice_import import RepeatedPurchases, import_invoice_rows
from ..domain.product_short_names import size_short_name
from ..domain.products import _clean_barcode, _to_decimal, _to_int, validate_ean
from ..models.products import ProductSize
from .stock_shortage import settled_message

logger = logging.getLogger(__name__)


def confirm_invoice_submission(form: Mapping[str, Any]) -> bool:
    """Zapisz zaakceptowane pozycje z sesji. ``False``: nic nie zapisano, mozna poprawic."""
    rows = session.get("invoice_rows") or []
    if not rows or form.get("review", session.get("invoice_review")) != session.get("invoice_review"):
        flash(
            "Nic nie zapisano: ta faktura jest już zatwierdzona albo w innej karcie "
            "otwarto kolejną. Otwórz ją jeszcze raz.",
            "error",
        )
        return True
    invoice_number = session.get("invoice_number")
    supplier = session.get("invoice_supplier")
    delivery_date = session.get("invoice_delivery_date")
    try:
        # Jedna transakcja na fakture, wiec po bledzie mozna zatwierdzic ja ponownie.
        with get_session() as db:
            delivery_date = delivery_date or datetime.now().strftime("%Y-%m-%d")
            repeats = RepeatedPurchases(db, invoice_number, delivery_date, supplier)
            settled = _record_rows(
                db, rows, form, invoice_number, supplier, delivery_date, repeats
            )
    except Exception as exc:
        logger.exception("Blad podczas potwierdzania faktury")
        flash(
            f"Faktura nie została zapisana, żadna pozycja nie weszła na stan: {exc}. "
            "Popraw dane i zatwierdź ją ponownie.",
            "error",
        )
        _keep_corrections(rows, form)
        return False
    flash("Zaimportowano fakturę", "success")
    if repeats.skipped:
        flash(
            f"Pominięto pozycje zapisane wcześniej z tej faktury: {repeats.skipped}. "
            "Nie weszły na stan drugi raz.",
            "warning",
        )
    message = settled_message(settled)
    if message:
        flash(message, "info")
    _clear_invoice_session()
    return True


def _keep_corrections(rows, form) -> None:
    """Zostaw w sesji to, co wpisano w formularzu, zeby nie wpisywac drugi raz."""
    fields = {"name": "Nazwa", "color": "Kolor", "size": "Rozmiar",
              "quantity": "Ilość", "price": "Cena", "barcode": "Barcode"}
    for idx, row in enumerate(rows):
        for field, column in fields.items():
            if f"{field}_{idx}" in form:
                row[column] = form[f"{field}_{idx}"]
        row["accept"] = f"accept_{idx}" in form
        if f"ps_id_{idx}" in form:
            row["matched_ps_id"] = int(form[f"ps_id_{idx}"] or 0) or None
    session["invoice_rows"] = rows


def _record_rows(db, rows, form, invoice_number, supplier, delivery_date, repeats) -> dict[str, int]:
    """Zapisz zaznaczone pozycje. Zwraca sztuki odjete, bo sprzedano je wczesniej."""
    settled: dict[str, int] = {}
    unmatched = []
    for idx, base in enumerate(rows):
        if not form.get(f"accept_{idx}"):
            continue
        quantity = form.get(f"quantity_{idx}", base.get("Ilość"))
        price = form.get(f"price_{idx}", base.get("Cena"))
        barcode = form.get(f"barcode_{idx}", base.get("Barcode"))
        units, unit_price = _to_int(quantity), _to_decimal(price)
        is_valid, problem = validate_ean(_clean_barcode(barcode))
        if not is_valid or units <= 0:
            raise ValueError(f"pozycja {idx + 1}: {problem or 'ilość musi być większa od zera'}")
        size_id = form.get(f"ps_id_{idx}")
        size = db.get(ProductSize, int(size_id)) if size_id else None
        if size_id and size is None:
            raise ValueError(f"pozycja {idx + 1} wskazuje usunięty produkt")
        if size is None:
            unmatched.append(
                {
                    "Nazwa": form.get(f"name_{idx}", base.get("Nazwa")),
                    "Kolor": form.get(f"color_{idx}", base.get("Kolor")),
                    "Rozmiar": form.get(f"size_{idx}", base.get("Rozmiar")),
                    "Ilość": quantity,
                    "Cena": price,
                    "Barcode": barcode,
                }
            )
            continue
        if repeats.already_recorded(size.product_id, size.size, units, unit_price):
            continue
        name = size_short_name(size)
        settled[name] = settled.get(name, 0) + record_purchase(
            size.product_id,
            size.size,
            units,
            unit_price,
            barcode=barcode,
            invoice_number=invoice_number,
            supplier=supplier,
            purchase_date=delivery_date,
            session=db,
        )
    if unmatched:
        taken_by_name = import_invoice_rows(
            unmatched,
            invoice_number=invoice_number,
            supplier=supplier,
            delivery_date=delivery_date,
            db=db,
            repeats=repeats,
        )
        for name, taken in taken_by_name.items():
            settled[name] = settled.get(name, 0) + taken
    return settled


def _clear_invoice_session() -> None:
    pdf_path = session.pop("invoice_pdf", None)
    if pdf_path:
        try:
            os.remove(pdf_path)
        except OSError:
            pass
    for key in ("rows", "number", "supplier", "delivery_date", "review", "details"):
        session.pop(f"invoice_{key}", None)
