"""Podglad faktury przed przyjeciem dostawy, wspolny dla PDF, arkusza i KSeF."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from flask import render_template, session, url_for

from ..domain.inventory import get_product_sizes
from ..domain.products import _to_decimal, _to_int
from .invoice_matching import match_invoice_rows


def start_review(
    rows,
    invoice_number=None,
    supplier=None,
    delivery_date=None,
    *,
    pdf_path=None,
    total: Decimal | None = None,
    other_lines=None,
) -> None:
    """Dopasuj pozycje do magazynu i zapamietaj je do zatwierdzenia."""
    rows, _ = match_invoice_rows(rows)
    for row in rows:
        # Watpliwa linia bez pary w magazynie zalozylaby nowy produkt.
        doubtful = row.get("uwaga") and not (row["matched_ps_id"] and _to_decimal(row["Cena"]))
        row["accept"] = not doubtful
    session["invoice_rows"] = rows
    session["invoice_number"] = invoice_number
    session["invoice_supplier"] = supplier
    session["invoice_delivery_date"] = delivery_date
    session["invoice_pdf"] = pdf_path
    session["invoice_review"] = uuid4().hex
    session["invoice_details"] = {
        "total": str(total) if total is not None else None,
        "other_lines": list(other_lines or []),
    }


def render_review():
    """Ekran zatwierdzania faktury z biezacej sesji."""
    rows = session["invoice_rows"]
    details = session.get("invoice_details") or {}
    product_sizes = get_product_sizes()
    names = {ps.ps_id: f"{ps.name} ({ps.color}) {ps.size}" for ps in product_sizes}
    for row in rows:
        row["matched_name"] = names.get(row.get("matched_ps_id"))
        if not row["matched_name"]:
            row["matched_ps_id"] = row["match_type"] = None
    total = Decimal(details["total"]) if details.get("total") else None
    rows_total = sum(
        (_to_decimal(row.get("Cena")) * _to_int(row.get("Ilość")) for row in rows), Decimal(0)
    )
    # Cena sztuki jest zaokraglona, wiec linia moze sie roznic o pol grosza na sztuke.
    tolerance = sum(_to_int(row.get("Ilość")) for row in rows) * Decimal("0.005")
    return render_template(
        "review_invoice.html",
        rows=rows,
        invoice_number=session.get("invoice_number"),
        supplier=session.get("invoice_supplier"),
        pdf_url=url_for("products.invoice_pdf") if session.get("invoice_pdf") else None,
        product_sizes=product_sizes,
        review_id=session.get("invoice_review") or "",
        other_lines=details.get("other_lines"),
        total=total,
        rows_total=rows_total,
        total_matches=total is not None and abs(total - rows_total) <= tolerance,
    )


__all__ = ["render_review", "start_review"]
