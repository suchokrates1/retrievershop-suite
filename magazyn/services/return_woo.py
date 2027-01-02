"""Synchronizacja zwrotow Woo / WebToffee EU Withdrawal."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

import requests

from ..db import get_session
from ..domain.money import money
from ..domain.returns import (
    RETURN_STATUS_CANCELLED,
    RETURN_STATUS_COMPLETED,
    RETURN_STATUS_PENDING,
)
from ..models.invoices import CORRECTION_RETURN
from ..models.orders import Order, OrderProduct
from ..models.returns import Return
from ..notifications.alerts import send_critical_alert
from ..settings_store import settings_store
from .agent_state import read_state, write_state
from .invoice_corrections import queue_correction
from .order_status import add_order_status
from .return_core import add_return_status_log, create_return_from_order
from .return_refunds import _delivery_to_refund, _items_amount, refund_marker
from .return_ship_instructions import ensure_instruction_token, instruction_page_url

logger = logging.getLogger(__name__)

WOO_RETURN_CARRIER = "WOO"
_WITHDRAWALS_KEY = "woo_withdrawals"
WITHDRAWAL_RETRY_DAYS = 30


def verify_woo_return_signature(body: bytes, signature: str) -> bool:
    """HMAC-SHA256 hex signature (X-Retriever-Signature)."""
    secret = (
        settings_store.get("WOO_RETURN_WEBHOOK_SECRET")
        or settings_store.get("WOO_WEBHOOK_SECRET")
        or ""
    )
    if not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = (signature or "").strip().lower()
    if provided.startswith("sha256="):
        provided = provided[7:]
    return hmac.compare_digest(expected, provided)


def _normalize_items(raw_items: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    items: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        qty = item.get("quantity") or item.get("qty") or 1
        try:
            qty = int(qty)
        except (TypeError, ValueError):
            qty = 1
        price = item.get("price_brutto")
        if price is None:
            price = item.get("price")
        items.append(
            {
                "name": item.get("name") or "Produkt",
                "quantity": qty,
                "ean": item.get("ean"),
                "sku": item.get("sku"),
                "product_size_id": item.get("product_size_id"),
                "price_brutto": price,
                "line_item_id": item.get("line_item_id"),
                "product_id": item.get("product_id"),
                "variation_id": item.get("variation_id"),
            }
        )
    return items


def _enrich_items_from_order(db, order_id: str, items: List[Dict[str, Any]]) -> None:
    """WebToffee podaje tylko nazwe i ilosc: cene i EAN bierzemy z zamowienia."""
    products = db.query(OrderProduct).filter(OrderProduct.order_id == order_id).all()
    by_name = {(p.name or "").strip().lower(): p for p in products}
    for item in items:
        product = by_name.get((item.get("name") or "").strip().lower())
        if product is None:
            continue
        if not item.get("price_brutto") and product.price_brutto is not None:
            item["price_brutto"] = float(product.price_brutto)
        for field in ("ean", "sku", "product_size_id"):
            if not item.get(field):
                item[field] = getattr(product, field)


def upsert_return_from_woo_withdrawal(
    payload: dict,
    *,
    log: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Utworz/aktualizuj Return z payloadu WebToffee / webhooku."""
    active_logger = log or logger
    withdrawal_id = payload.get("withdrawal_id")
    woo_order_id = payload.get("order_id")
    if not withdrawal_id or not woo_order_id:
        return {"ok": False, "error": "missing withdrawal_id or order_id"}

    magazyn_order_id = f"woo_{woo_order_id}"
    items = _normalize_items(payload.get("items"))
    reason = (payload.get("reason") or "").strip()
    notes = f"Wniosek WebToffee #{withdrawal_id}"
    if reason:
        notes = f"{notes}: {reason}"

    with get_session() as db:
        order = db.query(Order).filter(Order.order_id == magazyn_order_id).first()
        if not order:
            # Fallback: external_order_id / shop_order_id
            order = (
                db.query(Order)
                .filter(Order.external_order_id == str(woo_order_id))
                .first()
            )
        if not order:
            active_logger.warning(
                "Woo withdrawal %s: brak zamowienia %s w magazynie",
                withdrawal_id,
                magazyn_order_id,
            )
            return {
                "ok": False,
                "error": "order_not_found",
                "order_id": magazyn_order_id,
            }

        existing = (
            db.query(Return)
            .filter(Return.woo_withdrawal_id == str(withdrawal_id))
            .first()
        )
        created = existing is None
        _enrich_items_from_order(db, order.order_id, items)

    # create_return_from_order opens its own session
    return_record = create_return_from_order(
        order,
        return_carrier=WOO_RETURN_CARRIER,
        status=RETURN_STATUS_PENDING,
        notes=notes,
        woo_withdrawal_id=str(withdrawal_id),
        items=items or None,
        customer_name=payload.get("customer_name") or order.customer_name,
        log=active_logger,
    )
    if not return_record:
        return {"ok": False, "error": "create_failed", "order_id": order.order_id}

    token = ensure_instruction_token(return_record.id)

    if created:
        with get_session() as db:
            add_order_status(db, order.order_id, "zwrot", notes=notes)

    active_logger.info(
        "Woo withdrawal %s -> return #%s order=%s created=%s",
        withdrawal_id,
        return_record.id,
        order.order_id,
        created,
    )
    return {
        "ok": True,
        "created": created,
        "return_id": return_record.id,
        "order_id": order.order_id,
        "woo_withdrawal_id": str(withdrawal_id),
        "instruction_token": token,
        "instruction_url": instruction_page_url(token) if token else "",
    }


def _poll_withdrawals_from_wp(
    *,
    after_id: int = 0,
    limit: int = 50,
) -> List[dict]:
    base = (settings_store.get("WOO_URL") or "").rstrip("/")
    secret = (
        settings_store.get("WOO_RETURN_WEBHOOK_SECRET")
        or settings_store.get("WOO_WEBHOOK_SECRET")
        or ""
    )
    if not base or not secret:
        return []
    url = f"{base}/wp-json/retrievershop/v1/withdrawals"
    try:
        response = requests.get(
            url,
            params={"after_id": after_id, "limit": limit},
            headers={
                "X-Retriever-Secret": secret,
                "User-Agent": "retrievershop-magazyn/woo-returns",
            },
            timeout=30,
        )
        if response.status_code >= 400:
            logger.warning(
                "Woo withdrawals poll HTTP %s: %s",
                response.status_code,
                response.text[:300],
            )
            return []
        data = response.json() or {}
        rows = data.get("withdrawals") or []
        return rows if isinstance(rows, list) else []
    except Exception:
        logger.exception("Woo withdrawals poll failed")
        return []


def check_woo_customer_returns(*, log: Optional[logging.Logger] = None) -> Dict[str, int]:
    """Poll backup: pobierz wnioski WebToffee i upsert Return.

    Wniosek, ktorego nie udalo sie zapisac, zostaje na liscie i jest pobierany
    ponownie, chociaz kursor poszedl juz dalej.
    """
    active_logger = log or logger
    stats = {"created": 0, "existing": 0, "errors": 0, "fetched": 0}

    with get_session() as db:
        state = json.loads(read_state(db, _WITHDRAWALS_KEY) or "{}")
        stored = {
            int(wid)
            for (wid,) in db.query(Return.woo_withdrawal_id).filter(
                Return.woo_withdrawal_id.isnot(None)
            )
            if str(wid).isdigit()
        }
    # {numer wniosku: data pierwszej nieudanej proby}
    failed = {
        int(wid): since for wid, since in (state.get("failed") or {}).items()
        if int(wid) not in stored
    }
    cursor = max([int(state.get("cursor") or 0), *stored])

    rows = _poll_withdrawals_from_wp(after_id=cursor)
    for withdrawal_id in failed:
        rows += [
            row for row in _poll_withdrawals_from_wp(after_id=withdrawal_id - 1, limit=1)
            if str(row.get("withdrawal_id")) == str(withdrawal_id)
        ]
    stats["fetched"] = len(rows)
    today = datetime.now(timezone.utc).date()
    for payload in rows:
        try:
            result = upsert_return_from_woo_withdrawal(payload, log=active_logger)
        except Exception as exc:
            active_logger.error("Blad Woo withdrawal upsert: %s", exc)
            result = {"ok": False}
        withdrawal = str(payload.get("withdrawal_id") or "")
        if result.get("ok"):
            stats["created" if result.get("created") else "existing"] += 1
        else:
            stats["errors"] += 1
        if not withdrawal.isdigit():
            continue
        cursor = max(cursor, int(withdrawal))
        if result.get("ok"):
            failed.pop(int(withdrawal), None)
        else:
            failed.setdefault(int(withdrawal), today.isoformat())

    for withdrawal_id, since in list(failed.items()):
        if today - date.fromisoformat(since) > timedelta(days=WITHDRAWAL_RETRY_DAYS):
            del failed[withdrawal_id]
            send_critical_alert(
                "Wniosek o zwrot bez zamowienia",
                f"Wniosku #{withdrawal_id} ze sklepu nie udalo sie zapisac od {since}. "
                "Sprawdz go w panelu sklepu.",
            )
    with get_session() as db:
        write_state(db, _WITHDRAWALS_KEY, json.dumps({"cursor": cursor, "failed": failed}))
    return stats


def mark_woo_return_refunded_from_order(
    order_id: str,
    refunds: List[dict],
    *,
    whole_order: bool = False,
    log: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Sklep oddal pieniadze: oznacz zwroty, ktore ta kwota pokrywa.

    ``refunds``: zwroty z zamowienia w sklepie; ``whole_order``: sklep oddal wszystko.
    """
    refunded = sum((abs(Decimal(str(row.get("total") or 0))) for row in refunds), Decimal("0"))
    active_logger = log or logger
    with get_session() as db:
        order = db.get(Order, order_id)
        rows = (
            db.query(Return)
            .filter(Return.order_id == order_id, Return.status != RETURN_STATUS_CANCELLED)
            .order_by(Return.id)
            .populate_existing()
            .with_for_update()
            .all()
        )
        if not rows:
            return {"ok": False, "error": "no_return"}
        open_rows = [row for row in rows if not row.refund_processed]
        if not open_rows:
            return {"ok": True, "already": True}

        left = None
        if not whole_order and refunded < (order.payment_done or 0):
            left = refunded - sum(
                (row.refunded_amount or _items_amount(order, row) or Decimal("0"))
                for row in rows if row.refund_processed
            )
        settled = []
        for row in open_rows:
            amount = _items_amount(order, row)
            if left is not None:
                if not amount or amount > left:
                    continue
                left -= amount
            row.refund_processed = True
            row.refunded_amount = amount
            row.status = RETURN_STATUS_COMPLETED
            # Nasze polecenie, na ktore nie doszla odpowiedz: korekta tez jest nasza.
            ours = any(refund_marker(row.id) in str(item.get("reason")) for item in refunds)
            if ours:
                queue_correction(
                    db, order, CORRECTION_RETURN,
                    reason="Zwrot produktow (Woo)", return_id=row.id,
                )
            add_return_status_log(
                db, row.id, RETURN_STATUS_COMPLETED, "Zwrot pieniedzy wykryty w sklepie."
            )
            settled.append(row)
        if not settled:
            return {"ok": False, "error": "partial_refund"}
        manual = [
            row for row in settled
            if not any(refund_marker(row.id) in str(item.get("reason")) for item in refunds)
        ]
        if manual:
            _correct_manual_refund(
                db, order, rows, manual,
                money(order.payment_done) if whole_order else refunded,
            )
        active_logger.info("Woo reconcile order=%s returns=%s", order_id, [row.id for row in settled])
        return {"ok": True, "return_id": settled[0].id}


def _correct_manual_refund(db, order: Order, rows, manual, refunded: Decimal) -> None:
    """Korekta zwrotu zrobionego w panelu sklepu.

    Tylko gdy oddana kwota to dokladnie towar ze zwrotow albo towar z dostawa. Przy
    innej nie wiadomo, co poprawic na fakturze, wiec decyduje czlowiek.
    """
    if not order.wfirma_invoice_id:
        return
    amounts = [row.refunded_amount for row in rows if row.refund_processed]
    last = manual[-1]
    delivery = _delivery_to_refund(db, order, last)
    rest = None if None in amounts else refunded - sum(amounts)
    if rest is None or rest not in (0, delivery):
        note = (
            f"Sklep oddal {refunded} PLN, a to nie jest wartosc towaru ze zwrotu "
            "ani towaru z dostawa. Korekte faktury wystaw recznie w wFirma."
        )
        for row in manual:
            add_return_status_log(db, row.id, row.status, note)
        send_critical_alert("Korekta do wystawienia recznie", f"Zamowienie {order.order_id}. {note}")
        return
    last.refunded_delivery = rest > 0
    for row in manual:
        queue_correction(
            db, order, CORRECTION_RETURN,
            reason="Zwrot produktow (sklep)", return_id=row.id,
            include_delivery=row is last and rest > 0,
        )


__all__ = [
    "WOO_RETURN_CARRIER",
    "check_woo_customer_returns",
    "mark_woo_return_refunded_from_order",
    "upsert_return_from_woo_withdrawal",
    "verify_woo_return_signature",
]
