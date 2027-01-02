"""Korekty faktur wFirma: kolejka, wystawienie, mail i ponawianie.

Kazdy zwrot, zamiana i anulowanie ma wlasna korekte. Kolejna korekta wychodzi od
biezacego stanu faktury, czyli od pozycji z ostatniej korekty (tak wymaga wFirma).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Optional

from ..db import get_session
from ..models.invoices import (
    CORRECTION_FULL,
    CORRECTION_RETURN,
    CORRECTION_VARIANT,
    InvoiceCorrection,
)
from ..models.orders import Order
from ..models.returns import Return
from ..notifications.alerts import send_critical_alert
from .agent_state import write_state
from .invoice_once import create_document_once, pending_key

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 10


class CorrectionError(Exception):
    """Korekty nie da sie teraz wystawic."""


def order_corrections(db, order_id: str, *kinds: str) -> list[InvoiceCorrection]:
    query = db.query(InvoiceCorrection).filter(InvoiceCorrection.order_id == order_id)
    if kinds:
        query = query.filter(InvoiceCorrection.kind.in_(kinds))
    return query.order_by(InvoiceCorrection.id).all()


def issued_correction(
    db, order_id: str, correction_id: Optional[int] = None
) -> Optional[InvoiceCorrection]:
    """Wystawiona korekta zamowienia, domyslnie ostatnia."""
    for row in reversed(order_corrections(db, order_id)):
        if row.wfirma_id and correction_id in (None, row.id):
            return row
    return None


def queue_correction(
    db,
    order: Order,
    kind: str,
    *,
    reason: str,
    return_id: Optional[int] = None,
    **options,
) -> Optional[InvoiceCorrection]:
    """Dopisz korekte do wystawienia w transakcji wywolujacego.

    Zwraca istniejaca, gdy zdarzenie ma juz swoja. ``None``: zamowienie nie ma faktury.
    """
    if not order.wfirma_invoice_id:
        return None
    db.query(Order.order_id).filter(Order.order_id == order.order_id).with_for_update().first()
    for row in order_corrections(db, order.order_id):
        if row.kind == CORRECTION_FULL:
            return row
        if row.kind != kind:
            continue
        if kind == CORRECTION_RETURN and row.return_id == return_id:
            return row
        if kind == CORRECTION_VARIANT and not row.wfirma_id and _options(row) == options:
            return row
    row = InvoiceCorrection(
        order_id=order.order_id,
        return_id=return_id,
        kind=kind,
        reason=reason,
        options_json=json.dumps(options, ensure_ascii=False),
    )
    db.add(row)
    db.flush()
    return row


def _options(row: InvoiceCorrection) -> dict:
    return json.loads(row.options_json or "{}")


def issue_correction(correction_id: int) -> dict:
    """Wystaw korekte z kolejki i wyslij ja do klienta. Mozna wolac wielokrotnie."""
    result = {"success": False, "invoice_number": None, "errors": [], "already_exists": False}
    with get_session() as db:
        row = _locked(db, correction_id)
        result["already_exists"] = bool(row.wfirma_id)
        if not row.wfirma_id:
            try:
                result["errors"] = _create_document(db, row)
            except Exception as exc:
                logger.exception("Blad wystawienia korekty %s", correction_id)
                result["errors"] = [f"Blad wystawienia korekty wFirma: {exc}"]
                _record_failure(row, str(exc))
                return result
            # Numer zapisujemy od razu: blad PDF albo maila nie moze go zgubic.
            db.commit()
        result["success"] = True
        result["invoice_number"] = row.wfirma_number

    error = _send_to_customer(correction_id)
    if error:
        result["errors"].append(error)
    return result


def _locked(db, correction_id: int) -> InvoiceCorrection:
    """Korekty jednego zamowienia wystawiamy po kolei, bo druga zalezy od pierwszej."""
    order_id = (
        db.query(InvoiceCorrection.order_id)
        .filter(InvoiceCorrection.id == correction_id)
        .scalar()
    )
    db.query(Order.order_id).filter(Order.order_id == order_id).with_for_update().first()
    return db.get(InvoiceCorrection, correction_id, populate_existing=True)


def _record_failure(row: InvoiceCorrection, error: str) -> None:
    row.attempts = (row.attempts or 0) + 1
    row.last_error = error
    if row.attempts == MAX_ATTEMPTS:
        what = "Mail z korekta" if row.wfirma_id else "Korekta"
        send_critical_alert(
            f"{what} nie poszla",
            f"Zamowienie {row.order_id}, prob: {row.attempts}. {error}. Ponow z karty zamowienia.",
        )


def _create_document(db, row: InvoiceCorrection) -> list[str]:
    """Wystaw dokument w wFirma i zapisz numer. Zwraca ostrzezenia."""
    from ..wfirma_api import WFirmaClient
    from ..wfirma_api.invoices import add_correction, current_lines, find_document_by_description

    order = db.get(Order, row.order_id)
    others = [item for item in order_corrections(db, row.order_id) if item.id != row.id]
    if any(item.id < row.id and not item.wfirma_id for item in others):
        raise CorrectionError("Najpierw musi powstac wczesniejsza korekta tego zamowienia")
    issued = [item for item in others if item.wfirma_id]
    original_id = int(order.wfirma_invoice_id)
    client = WFirmaClient.from_settings()
    original, lines = current_lines(client, original_id, [item.wfirma_id for item in issued])
    contents, warnings = _corrected_contents(db, row, lines, issued)

    state_key = pending_key(row.order_id, f"correction:{row.id}")
    document = create_document_once(
        state_key,
        find=lambda: find_document_by_description(
            client, row.reason, parent_id=original_id,
            exclude=[item.wfirma_id for item in issued],
        ),
        create=lambda: add_correction(client, original, contents, row.reason),
    )
    row.wfirma_id = int(document["invoice_id"])
    row.wfirma_number = document["invoice_number"]
    row.total = str(document["total"])
    row.last_error = None
    row.attempts = 0
    # Kolumny zamowienia pokazuja ostatnia korekte; czyta je poprzednia wersja aplikacji.
    order.wfirma_correction_id = row.wfirma_id
    order.wfirma_correction_number = row.wfirma_number
    write_state(db, state_key, None)
    return warnings


def _corrected_contents(db, row, lines, issued) -> tuple[list[dict], list[str]]:
    """Pozycje korekty: z ``parent`` zmieniaja ilosc, bez niego dochodza."""
    options = _options(row)
    if row.kind == CORRECTION_VARIANT:
        return _variant_contents(lines, options["old_name"], options["new_name"]), []
    if row.kind == CORRECTION_FULL:
        return [_with_count(line, 0) for line in lines if _count(line)], []

    include_delivery = options.get("include_delivery", False)
    return_record = db.get(Return, row.return_id) if row.return_id else None
    if return_record is None:
        raise CorrectionError("Zwrot tej korekty juz nie istnieje")
    items = json.loads(return_record.items_json or "[]")
    if not items:  # zwrot bez listy pozycji obejmuje cale zamowienie
        return [
            _with_count(line, 0) for line in lines
            if _count(line) and (include_delivery or not _is_delivery(line))
        ], []
    renamed = {
        _key(_options(item).get("old_name")): _options(item).get("new_name")
        for item in issued
        if item.kind == CORRECTION_VARIANT and _options(item).get("old_name")
    }
    counts, warnings = match_return_to_lines(
        items, lines, include_delivery=include_delivery, renamed=renamed
    )
    if not counts:
        raise CorrectionError(
            "; ".join(warnings) or "Nie dopasowano zadnej pozycji zwrotu do faktury"
        )
    return [_with_count(line, counts[line["id"]]) for line in lines if line["id"] in counts], warnings


def _with_count(line: dict, count) -> dict:
    return {
        "name": line["name"],
        "count": count,
        "price": line["price"],
        "unit": line.get("unit", "szt."),
        "vat_code": line.get("vat_code", {"id": 233}),
        "parent": {"id": int(line["id"])},
    }


def _variant_contents(lines: list[dict], old_name: str, new_name: str) -> list[dict]:
    """wFirma nie zmienia nazwy pozycji: zerujemy stara i dodajemy nowa w tej samej cenie."""
    line = _find_line(lines, {line["id"]: _count(line) for line in lines}, old_name)
    if line is None:
        raise CorrectionError(f"Nie dopasowano pozycji faktury do wariantu „{old_name}”")
    new_line = _with_count(line, line["count"]) | {"name": new_name}
    del new_line["parent"]
    return [_with_count(line, 0), new_line]


def _key(name) -> str:
    return (name or "").strip().lower()


def _count(line: dict) -> int:
    return int(float(line.get("count") or 0))


def _is_delivery(line: dict) -> bool:
    return _key(line["name"]).startswith("dostawa")


def _find_line(
    lines: list[dict], counts: dict, name: str, renamed: Optional[dict[str, str]] = None
) -> Optional[dict]:
    """Pozycja o tej nazwie, na ktorej zostala jeszcze jakas sztuka.

    Podobna nazwa wystarcza tylko wtedy, gdy dokladnej nie ma na fakturze wcale
    i pasuje dokladnie jedna pozycja.
    """
    key, known = _key(name), False
    for _ in range(len(renamed or {}) + 1):
        same = [line for line in lines if _key(line["name"]) == key]
        for line in same:
            if counts[line["id"]] > 0:
                return line
        known = known or bool(same)
        if key not in (renamed or {}):
            break
        key = _key(renamed[key])
    if known or not key:
        return None
    similar = [line for line in lines if key in _key(line["name"]) or _key(line["name"]) in key]
    if len(similar) == 1 and counts[similar[0]["id"]] > 0:
        return similar[0]
    return None


def match_return_to_lines(
    return_items: list[dict],
    lines: list[dict],
    *,
    include_delivery: bool = False,
    renamed: Optional[dict[str, str]] = None,
) -> tuple[dict, list[str]]:
    """Ilosci pozycji faktury po zwrocie: ``{id pozycji: nowa ilosc}`` i ostrzezenia.

    Zwrot schodzi z kolejnych pozycji o tej samej nazwie. ``renamed`` prowadzi od
    nazwy z oferty do pozycji dodanej po zamianie wariantu.
    """
    counts = {line["id"]: _count(line) for line in lines}
    changed: dict = {}
    warnings = []
    for item in return_items:
        name = (item.get("name") or "").strip()
        left = int(item.get("quantity") or 1)
        while left > 0:
            line = _find_line(lines, counts, name, renamed)
            if line is None:
                warnings.append(f"Nie dopasowano pozycji zwrotu: '{name}' x{left} (brak na fakturze)")
                break
            taken = min(left, counts[line["id"]])
            counts[line["id"]] -= taken
            changed[line["id"]] = counts[line["id"]]
            left -= taken
    if include_delivery and changed:
        changed.update({line["id"]: 0 for line in lines if _is_delivery(line) and _count(line)})
    return changed, warnings


def _send_to_customer(correction_id: int) -> Optional[str]:
    """Wyslij korekte z PDF. Zwraca blad albo ``None``."""
    from ..wfirma_api import WFirmaClient, download_invoice_pdf
    from .email_service import send_invoice_correction
    from .notification_delivery import _mark_email_sent

    with get_session() as db:
        row = _locked(db, correction_id)
        order = db.get(Order, row.order_id)
        if row.emailed_at or not order.email:
            return None
        options = _options(row)
        refund = None
        if options.get("include_refund_amount", row.kind != CORRECTION_VARIANT):
            return_record = db.get(Return, row.return_id) if row.return_id else None
            refund = (return_record and return_record.refunded_amount) or row.total
        try:
            pdf = download_invoice_pdf(WFirmaClient.from_settings(), row.wfirma_id)
            delivery = send_invoice_correction(
                order,
                reason=row.reason,
                refund_amount=abs(float(refund)) if refund else None,
                pdf_data=pdf,
                pdf_filename=pdf_filename(row.wfirma_number),
                invoice_number=row.wfirma_number,
                is_unclaimed=options.get("is_unclaimed", False),
            )
            error = None if delivery.success else delivery.error or "nieznany blad"
        except Exception as exc:
            error = str(exc)
        if error:
            _record_failure(row, error)
            return f"Nie wyslano korekty do klienta: {error}"
        row.emailed_at = datetime.now()
        row.last_error = None
        _mark_email_sent(db, order, "correction", delivery)
    return None


def pdf_filename(number: Optional[str]) -> str:
    return f"{(number or 'dokument').replace('/', '_').replace(chr(92), '_')}.pdf"


def retry_corrections() -> dict[str, int]:
    """Ponow korekty, ktorych nie wystawiono albo nie wyslano do klienta."""
    with get_session() as db:
        ids = [
            row.id
            for row in db.query(InvoiceCorrection.id)
            .join(Order, Order.order_id == InvoiceCorrection.order_id)
            .filter(
                InvoiceCorrection.attempts < MAX_ATTEMPTS,
                InvoiceCorrection.wfirma_id.is_(None)
                | (InvoiceCorrection.emailed_at.is_(None) & (Order.email != "")),
            )
            .order_by(InvoiceCorrection.id)
        ]
    stats = {"processed": 0, "success": 0, "errors": 0}
    for correction_id in ids:
        stats["processed"] += 1
        try:
            ok = not issue_correction(correction_id)["errors"]
        except Exception:
            logger.exception("Blad ponawiania korekty %s", correction_id)
            ok = False
        stats["success" if ok else "errors"] += 1
    return stats


def generate_correction_invoice(
    order_id: str,
    reason: str = "",
    return_id: Optional[int] = None,
    include_delivery: bool = False,
    *,
    include_refund_amount: bool = True,
    is_unclaimed: bool = False,
) -> dict:
    """Wystaw korekte zwrotu (``return_id``) albo zerujaca cale zamowienie.

    Zwraca ``success``, ``invoice_number``, ``errors``, ``already_exists``;
    ``skipped`` znaczy, ze zamowienie nie ma faktury i nie ma czego korygowac.
    """
    if return_id is not None:
        kind, default = CORRECTION_RETURN, f"Zwrot produktow z zamowienia {order_id}"
    else:
        kind, default = CORRECTION_FULL, f"Korekta zerujaca do zamowienia {order_id}"
    return _queue_and_issue(
        order_id, kind, reason=reason or default, return_id=return_id,
        include_delivery=include_delivery,
        include_refund_amount=include_refund_amount, is_unclaimed=is_unclaimed,
    )


def generate_variant_correction_invoice(order_id: str, old_name: str, new_name: str) -> dict:
    """Korekta zmiany wariantu: ta sama ilosc i cena, nowa nazwa."""
    result = _queue_and_issue(
        order_id, CORRECTION_VARIANT, reason=f"Zmiana wariantu: {old_name} → {new_name}",
        old_name=old_name, new_name=new_name,
    )
    if result.get("skipped"):
        return result | {"success": True, "errors": []}
    return result


def _queue_and_issue(order_id: str, kind: str, **details) -> dict:
    with get_session() as db:
        order = db.get(Order, order_id)
        row = queue_correction(db, order, kind, **details) if order else None
        correction_id = row.id if row else None
    if correction_id is None:
        error = (
            f"Zamowienie {order_id} nie ma wystawionej faktury wFirma"
            if order else f"Zamowienie {order_id} nie znalezione"
        )
        return {
            "success": False, "invoice_number": None, "errors": [error],
            "already_exists": False, "skipped": order is not None,
        }
    return issue_correction(correction_id)


def correction_summary(correction: dict) -> str:
    """Zdanie o korekcie do komunikatu dla osoby, ktora rozlicza zwrot."""
    if correction.get("skipped"):
        return ""
    problems = "; ".join(correction.get("errors") or [])
    if not correction.get("success"):
        return f"UWAGA: korekta nie zostala wystawiona ({problems}). System ponowi probe."
    note = f"Korekta {correction['invoice_number']}"
    return f"{note} (UWAGA: {problems})" if problems else note


__all__ = [
    "MAX_ATTEMPTS",
    "correction_summary",
    "generate_correction_invoice",
    "generate_variant_correction_invoice",
    "issue_correction",
    "issued_correction",
    "match_return_to_lines",
    "order_corrections",
    "pdf_filename",
    "queue_correction",
    "retry_corrections",
]
