"""Logika biznesowa dla skanowania etykiet i kodów."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, MutableMapping, Optional

from sqlalchemy import desc, text

from ..db import db_connect, get_session
from ..domain.product_short_names import size_short_name
from ..models.orders import OrderProduct, OrderStatusLog
from ..models.printing import PrintedOrder, ScanLog
from ..parsing import parse_product_info
from ..services.order_status import add_order_status


logger = logging.getLogger(__name__)

AUTO_PACK_SCAN_TTL_SECONDS = 120
AUTO_PACK_REQUIRED_STATUS = "wydrukowano"
AUTO_PACK_TARGET_STATUS = "spakowano"
# Krotszy fragment kodu pasuje do wielu numerow przesylek
MIN_PARTIAL_CODE_LENGTH = 6
UNRESOLVED_ITEM_MESSAGE = (
    "Nie spakowano. W zamówieniu jest produkt bez powiązania z magazynem. "
    "Sprawdź paczkę i oznacz ją ręcznie"
)


class AmbiguousBarcode(Exception):
    """Kod pasuje do wiecej niz jednej paczki."""


@dataclass(frozen=True)
class AutoPackResult:
    """Wynik próby automatycznego spakowania zamówienia."""

    status: str
    order_id: str | None = None
    flash_message: str | None = None
    flash_category: str | None = None
    state_modified: bool = False
    # (spakowane, wszystkie) - tylko gdy ten skan trafil w brakujaca sztuke
    progress: tuple[int, int] | None = None
    # Powod, dla ktorego paczka nie zostala spakowana. Musi byc wypowiedziany.
    blocked_message: str | None = None


def parse_last_order_data(raw: Any) -> dict[str, Any]:
    """Zwróć dane zamówienia niezależnie od formatu zapisu."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def barcode_scan_candidates(barcode: str) -> list[str]:
    """Rozszerz kod skanera o warianty używane na etykietach przewoźników."""
    barcode = barcode.strip()
    if not barcode:
        return []

    candidates = [barcode]
    if "+" in barcode:
        upper = barcode.upper()
        if upper.startswith("2L"):
            # Routing DHL/Orlen: unikalny jest prefiks przed '+', sufiks bywa wspólny.
            prefix = barcode.split("+", 1)[0].strip()
            if prefix:
                candidates.append(prefix)
        else:
            for part in barcode.split("+"):
                part = part.strip()
                if part:
                    candidates.append(part)

    if barcode.upper().startswith("JJD"):
        digits = re.sub(r"\D", "", barcode)
        if digits:
            candidates.append(digits)
            if len(digits) >= 11:
                candidates.append(digits[-11:])

    seen: set[str] = set()
    unique: list[str] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


def _order_codes(order_data: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Identyfikatory paczek i numery listow przewozowych zamowienia."""
    package_ids = [str(value).strip() for value in order_data.get("package_ids") or [] if value]
    waybills = [str(value).strip() for value in order_data.get("tracking_numbers") or [] if value]
    waybills.append(str(order_data.get("delivery_package_nr") or "").strip())
    return package_ids, [value for value in waybills if value]


def barcode_equals_order_code(order_data: dict[str, Any], barcode: str) -> bool:
    """Kod z etykiety jest dokladnie numerem paczki."""
    package_ids, waybills = _order_codes(order_data)
    codes = {*package_ids, *waybills}
    return any(candidate in codes for candidate in barcode_scan_candidates(barcode))


def barcode_matches_order(order_data: dict[str, Any], barcode: str) -> bool:
    """Sprawdź, czy kod z etykiety pasuje do zapisanych danych zamówienia."""
    if barcode_equals_order_code(order_data, barcode):
        return True
    _package_ids, waybills = _order_codes(order_data)
    return any(
        len(shorter) >= MIN_PARTIAL_CODE_LENGTH and shorter in longer
        for candidate in barcode_scan_candidates(barcode)
        for waybill in waybills
        for shorter, longer in [sorted((candidate, waybill), key=len)]
    )


def record_scan_event(
    scan_type: str,
    barcode: str,
    success: bool,
    *,
    result_data: Any = None,
    error_message: str | None = None,
    user_id: int | None = None,
    log: logging.Logger | None = None,
) -> None:
    """Zapisz zdarzenie skanu do bazy na potrzeby audytu i diagnostyki."""
    try:
        with get_session() as db_session:
            db_session.add(
                ScanLog(
                    scan_type=scan_type,
                    barcode=barcode,
                    success=success,
                    result_data=json.dumps(result_data) if result_data else None,
                    error_message=error_message,
                    user_id=user_id,
                )
            )
    except Exception as exc:
        target_log = log or logger
        target_log.warning("Nie udało się zapisać logu skanu: %s", exc)


def check_and_auto_pack(
    scan_state: MutableMapping[str, Any],
    *,
    now: float | None = None,
    max_scan_age_seconds: int = AUTO_PACK_SCAN_TTL_SECONDS,
    log: logging.Logger | None = None,
) -> AutoPackResult:
    """Sprawdź, czy ostatni skan produktu i etykiety pozwalają spakować zamówienie."""
    target_log = log or logger
    last_product = scan_state.get("last_product_scan") or {}
    last_label = scan_state.get("last_label_scan") or {}

    if not last_product or not last_label:
        target_log.info(
            "Auto-pack check: product=%s, label=%s",
            bool(last_product),
            bool(last_label),
        )
        return AutoPackResult(status="waiting")

    current_timestamp = time.time() if now is None else now
    product_age = _scan_age_seconds(last_product, current_timestamp)
    label_age = _scan_age_seconds(last_label, current_timestamp)
    target_log.info(
        "Auto-pack check: product_age=%.1fs, label_age=%.1fs",
        product_age,
        label_age,
    )

    if product_age > max_scan_age_seconds or label_age > max_scan_age_seconds:
        target_log.info("Auto-pack: Timeout - skany za stare")
        _clear_auto_pack_state(scan_state)
        return AutoPackResult(status="expired", state_modified=True)

    order_id = str(last_label.get("order_id") or "").strip()
    product_size_id = _to_positive_int(last_product.get("product_size_id"))
    if not order_id or product_size_id is None:
        return AutoPackResult(status="invalid_scan")

    with get_session() as db_session:
        latest_status = (
            db_session.query(OrderStatusLog)
            .filter(OrderStatusLog.order_id == order_id)
            .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
            .first()
        )
        current_status = latest_status.status if latest_status else "nieznany"
        target_log.info("Auto-pack: order_id=%s, current_status=%s", order_id, current_status)

        if not latest_status or latest_status.status != AUTO_PACK_REQUIRED_STATUS:
            target_log.info("Auto-pack: Status nie jest '%s' - pomijam", AUTO_PACK_REQUIRED_STATUS)
            return AutoPackResult(status="wrong_status", order_id=order_id)

        order_products = (
            db_session.query(OrderProduct)
            .filter(OrderProduct.order_id == order_id)
            .all()
        )
        required_counts = _required_product_counts(order_products)
        has_unresolved = any(
            _to_positive_int(item.product_size_id) is None for item in order_products
        )
        if not required_counts:
            target_log.warning("Auto-pack: Brak produktów z product_size_id dla zamówienia %s", order_id)
            return AutoPackResult(
                status="no_required_products",
                order_id=order_id,
                flash_message=UNRESOLVED_ITEM_MESSAGE if has_unresolved else None,
                flash_category="warning",
                blocked_message=UNRESOLVED_ITEM_MESSAGE if has_unresolved else None,
            )

        if product_size_id not in required_counts:
            target_log.warning(
                "Auto-pack: Produkt %s NIE należy do zamówienia %s",
                product_size_id,
                order_id,
            )
            return AutoPackResult(
                status="product_mismatch",
                order_id=order_id,
                flash_message="Zeskanowany produkt nie należy do tej paczki!",
                flash_category="warning",
            )

        tracked_orders = scan_state.get("scanned_products_for_order") or {}
        order_key = str(order_id)
        scanned_counts, scan_keys = _normalize_order_tracking(tracked_orders.get(order_key))
        already_matched = _matched_scan_total(required_counts, scanned_counts)
        scan_key = _product_scan_key(last_product)
        state_modified = False
        if scan_key not in scan_keys:
            scanned_counts[product_size_id] += 1
            scan_keys.add(scan_key)
            state_modified = True

        tracked_orders[order_key] = _serialize_order_tracking(scanned_counts, scan_keys)
        scan_state["scanned_products_for_order"] = tracked_orders

        scanned_total = _matched_scan_total(required_counts, scanned_counts)
        required_total = sum(required_counts.values())
        missing_total = required_total - scanned_total
        progress = (
            (scanned_total, required_total) if scanned_total > already_matched else None
        )
        if missing_total > 0:
            target_log.info(
                "Auto-pack: Zeskanowano %s/%s produktów dla zamówienia %s",
                scanned_total,
                required_total,
                order_id,
            )
            return AutoPackResult(
                status="partial",
                order_id=order_id,
                flash_message=f"Zeskanowano {scanned_total}/{required_total} produktów",
                flash_category="info",
                state_modified=state_modified,
                progress=progress,
            )

        if has_unresolved:
            target_log.warning("Auto-pack: %s ma pozycje bez product_size_id", order_id)
            return AutoPackResult(
                status="unresolved_items",
                order_id=order_id,
                flash_message=UNRESOLVED_ITEM_MESSAGE,
                flash_category="warning",
                state_modified=state_modified,
                progress=progress,
                blocked_message=UNRESOLVED_ITEM_MESSAGE,
            )

        add_order_status(
            db_session,
            order_id,
            AUTO_PACK_TARGET_STATUS,
            notes="Automatycznie spakowano po zeskanowaniu etykiety i produktów",
        )
        target_log.info("AUTO-PACK SUCCESS: Zamówienie %s -> %s", order_id, AUTO_PACK_TARGET_STATUS)

        _clear_auto_pack_state(scan_state, order_key=order_key)
        return AutoPackResult(
            status="packed",
            order_id=order_id,
            flash_message=f"Spakowano zamówienie {order_id}!",
            flash_category="success",
            state_modified=True,
            progress=(required_total, required_total),
        )


def load_order_for_barcode(barcode: str) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Wczytaj zamówienie dla kodu etykiety lub numeru śledzenia.

    Najpierw dokladny numer, potem fragment. Gdy pasuje kilka zamowien,
    podnosi ``AmbiguousBarcode`` zamiast zgadywac.
    """
    barcode = barcode.strip()
    if not barcode:
        return None, None

    orders = _printed_orders()
    queued = _queued_orders(known=orders)
    if barcode in orders:
        return barcode, orders[barcode]
    if barcode in queued:
        return barcode, queued[barcode]

    for candidates in (orders, queued):
        for matches in (barcode_equals_order_code, barcode_matches_order):
            found = [
                (order_id, data)
                for order_id, data in candidates.items()
                if matches(data, barcode)
            ]
            if len(found) > 1:
                raise AmbiguousBarcode(barcode)
            if found:
                return found[0]
    return None, None


def _printed_orders() -> dict[str, dict[str, Any]]:
    with get_session() as db_session:
        rows = db_session.query(PrintedOrder.order_id, PrintedOrder.last_order_data).all()
    return _parsed_orders(rows)


def _queued_orders(*, known: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Etykiety czekajace na wydruk, ktorych nie ma jeszcze w wydrukowanych."""
    try:
        with db_connect() as conn:
            rows = conn.execute(
                text("SELECT order_id, last_order_data FROM label_queue")
            ).fetchall()
    except Exception as exc:
        logger.debug("Nie udało się sprawdzić kolejki etykiet: %s", exc)
        return {}
    return {key: data for key, data in _parsed_orders(rows).items() if key not in known}


def _parsed_orders(rows) -> dict[str, dict[str, Any]]:
    parsed = {order_id: parse_last_order_data(raw) for order_id, raw in rows}
    return {order_id: data for order_id, data in parsed.items() if data}


def label_products(order_id: str | None, order_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Zawartosc paczki do pokazania i odczytania.

    Produkty powiazane z magazynem maja skrocona nazwe. Dane z etykiety zostaja
    dla zamowien, ktorych nie ma juz w bazie.
    """
    with get_session() as db_session:
        items = (
            db_session.query(OrderProduct)
            .filter(OrderProduct.order_id == order_id)
            .order_by(OrderProduct.id)
            .all()
            if order_id
            else []
        )
        if items:
            return [_order_item_view(item) for item in items]
    return [_title_view(item, item.get("quantity", 0)) for item in order_data.get("products") or []]


def _order_item_view(item: OrderProduct) -> dict[str, Any]:
    size = item.product_size
    if size is None or size.product is None:
        return _title_view({"name": item.name}, item.quantity)
    return {
        "name": size.product.name,
        "short_name": size_short_name(size),
        "size": size.size,
        "color": size.product.color or "",
        "quantity": item.quantity,
    }


def _title_view(item: dict[str, Any], quantity: Any) -> dict[str, Any]:
    """Pozycja znana tylko z tytulu oferty."""
    name, size, color = parse_product_info(item)
    name = name or item.get("name") or ""
    shown_size = "" if size == "Uniwersalny" else size
    return {
        "name": name,
        "short_name": " ".join(part for part in (name, shown_size, color.lower()) if part),
        "size": size,
        "color": color,
        "quantity": quantity,
    }


def _scan_age_seconds(scan_data: dict[str, Any], current_timestamp: float) -> float:
    try:
        return current_timestamp - float(scan_data.get("timestamp") or 0)
    except (TypeError, ValueError):
        return float("inf")


def _to_positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _clear_auto_pack_state(scan_state: MutableMapping[str, Any], *, order_key: str | None = None) -> None:
    scan_state.pop("last_product_scan", None)
    scan_state.pop("last_label_scan", None)
    if order_key is None:
        scan_state.pop("scanned_products_for_order", None)
        return

    tracked_orders = scan_state.get("scanned_products_for_order") or {}
    tracked_orders.pop(order_key, None)
    if tracked_orders:
        scan_state["scanned_products_for_order"] = tracked_orders
    else:
        scan_state.pop("scanned_products_for_order", None)


def _required_product_counts(order_products: list[OrderProduct]) -> Counter[int]:
    counts: Counter[int] = Counter()
    for order_product in order_products:
        product_size_id = _to_positive_int(order_product.product_size_id)
        if product_size_id is None:
            continue
        quantity = _to_positive_int(order_product.quantity) or 1
        counts[product_size_id] += quantity
    return counts


def _normalize_order_tracking(raw_tracking: Any) -> tuple[Counter[int], set[str]]:
    counts: Counter[int] = Counter()
    scan_keys: set[str] = set()

    if isinstance(raw_tracking, dict) and isinstance(raw_tracking.get("counts"), dict):
        for raw_product_size_id, raw_count in raw_tracking["counts"].items():
            product_size_id = _to_positive_int(raw_product_size_id)
            count = _to_positive_int(raw_count)
            if product_size_id is not None and count is not None:
                counts[product_size_id] += count
        scan_keys = {str(scan_key) for scan_key in raw_tracking.get("scan_keys", []) if scan_key}
        return counts, scan_keys

    if isinstance(raw_tracking, list):
        for raw_product_size_id in raw_tracking:
            product_size_id = _to_positive_int(raw_product_size_id)
            if product_size_id is not None:
                counts[product_size_id] += 1

    return counts, scan_keys


def _serialize_order_tracking(scanned_counts: Counter[int], scan_keys: set[str]) -> dict[str, Any]:
    return {
        "counts": {
            str(product_size_id): count
            for product_size_id, count in scanned_counts.items()
            if count > 0
        },
        "scan_keys": sorted(scan_keys),
    }


def _product_scan_key(last_product: dict[str, Any]) -> str:
    explicit_key = last_product.get("scan_key")
    if explicit_key:
        return str(explicit_key)
    return ":".join(
        str(last_product.get(part) or "")
        for part in ("barcode", "product_size_id", "timestamp")
    )


def _matched_scan_total(required_counts: Counter[int], scanned_counts: Counter[int]) -> int:
    return sum(
        min(scanned_counts.get(product_size_id, 0), required_count)
        for product_size_id, required_count in required_counts.items()
    )


__all__ = [
    "AUTO_PACK_REQUIRED_STATUS",
    "AUTO_PACK_SCAN_TTL_SECONDS",
    "AUTO_PACK_TARGET_STATUS",
    "AmbiguousBarcode",
    "AutoPackResult",
    "barcode_matches_order",
    "barcode_scan_candidates",
    "check_and_auto_pack",
    "label_products",
    "load_order_for_barcode",
    "parse_last_order_data",
    "record_scan_event",
]
