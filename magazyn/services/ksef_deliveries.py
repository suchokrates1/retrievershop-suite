"""Faktury zakupowe z KSeF czekajace na przyjecie jako dostawa."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from ..db import get_session
from ..domain.invoice_import import invoice_key
from ..domain.ksef_invoice import KsefInvoice, parse_ksef_xml
from ..ksef_api import KsefClient, KsefError
from ..models.printing import AgentState
from ..models.products import PurchaseBatch
from .agent_state import read_state, write_state

TIPTOP_NIP = "5992999304"
DAYS = 90
# KSeF pozwala na 20 zapytan o liste na godzine.
REFRESH_AFTER = timedelta(minutes=5)
_LIST, _SKIPPED = "ksef_invoices", "ksef_skipped:"


def delivery_invoices(show_all: bool = False) -> dict:
    """Lista do ekranu. Gdy KSeF nie odpowiada, zostaje ostatnio pobrana."""
    with get_session() as db:
        saved = json.loads(read_state(db, _LIST) or "{}")
    error = None
    now = datetime.now(timezone.utc)
    if not saved or now - datetime.fromisoformat(saved["at"]) > REFRESH_AFTER:
        try:
            saved = _download(now)
        except KsefError as exc:
            error = str(exc)
    invoices = _with_status(saved.get("invoices", []))
    return {
        "invoices": [item for item in invoices if show_all or item["status"] == "new"],
        "hidden": sum(item["status"] != "new" for item in invoices),
        "fetched_at": datetime.fromisoformat(saved["at"]).astimezone() if saved else None,
        "error": error,
    }


def download_invoice(ksef_number: str) -> KsefInvoice:
    return parse_ksef_xml(KsefClient.from_settings().invoice_xml(ksef_number))


def set_skipped(ksef_number: str, skipped: bool) -> None:
    """Ukryj fakture na liscie albo ja przywroc."""
    with get_session() as db:
        write_state(db, _SKIPPED + ksef_number, "1" if skipped else None)


def _download(now: datetime) -> dict:
    found = KsefClient.from_settings().purchase_invoices(TIPTOP_NIP, now - timedelta(days=DAYS))
    saved = {
        "at": now.isoformat(),
        "invoices": [
            {
                "ksef_number": item["ksefNumber"],
                "number": item["invoiceNumber"],
                "date": item["issueDate"],
                "supplier": (item.get("seller") or {}).get("name") or "TIP-TOP",
                "total": item.get("grossAmount"),
            }
            for item in found
        ],
    }
    with get_session() as db:
        write_state(db, _LIST, json.dumps(saved))
    return saved


def _with_status(invoices: list[dict]) -> list[dict]:
    with get_session() as db:
        skipped = {
            key.removeprefix(_SKIPPED)
            for (key,) in db.query(AgentState.key).filter(AgentState.key.startswith(_SKIPPED))
        }
        accepted = {
            invoice_key(number)
            for (number,) in db.query(PurchaseBatch.invoice_number).distinct()
            if number
        }

    def status(invoice):
        if invoice_key(invoice["number"]) in accepted:
            return "accepted"
        return "skipped" if invoice["ksef_number"] in skipped else "new"

    return [{**invoice, "status": status(invoice)} for invoice in invoices]


__all__ = ["delivery_invoices", "download_invoice", "set_skipped"]
