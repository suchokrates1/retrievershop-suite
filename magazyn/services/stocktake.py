"""Logika remanentu: punkt odniesienia skanow, raport i zatwierdzanie stanow.

Zasady:
- ``expected_qty`` to stan systemowy z chwili PIERWSZEGO skanu pozycji, a dla
  pozycji nieskanowanych - z chwili zakonczenia remanentu.
- Zatwierdzenie nanosi ROZNICE (policzone - oczekiwane) na biezacy stan, wiec
  sprzedaz, dostawy i zwroty z czasu remanentu zostaja zachowane.
- Brak skanu nie znaczy "zero". Nieskanowane pozycje zeruje tylko jawne
  wskazanie kategorii policzonej w calosci.
- ``final_qty`` to stan koncowy zamrozony przy zakonczeniu: ruchy po skanie sa
  juz w nim, a sztuki sprzedane i jeszcze niespakowane odjete. Z niego powstaje
  PDF, wiec pozniejsza sprzedaz nie zmienia protokolu.
- Kazdy skan (takze nieznany kod) trafia do ``scan_logs``.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Iterable, List, Optional

from sqlalchemy import func

from ..db import TWOPLACES
from ..domain.financial import FinancialCalculator
from ..domain.order_status_query import order_ids_in_status
from ..models.orders import OrderProduct
from ..models.printing import ScanLog
from ..models.products import ProductSize, Sale
from ..models.stocktakes import Stocktake, StocktakeItem
from . import stock_shortage
from .stock_adjust import apply_stock_adjustment

logger = logging.getLogger(__name__)

NO_CATEGORY = "Bez kategorii"
SCAN_TYPE_PREFIX = "stocktake:"
UNDONE_TYPE_PREFIX = "stocktake_undone:"
MANUAL_BARCODE = "recznie"
# Sprzedane, ale stan schodzi dopiero przy pakowaniu.
WAITING_FOR_PACKING = ("pobrano", "wydrukowano", "blad_druku")


def _scan_type(stocktake_id: int) -> str:
    return f"{SCAN_TYPE_PREFIX}{stocktake_id}"


def category_of(product_size: Optional[ProductSize]) -> str:
    product = product_size.product if product_size else None
    return (product.category if product else None) or NO_CATEGORY


def record_scan(
    db,
    stocktake_id: int,
    barcode: str,
    *,
    product_size: Optional[ProductSize] = None,
    user_id: Optional[int] = None,
) -> None:
    """Dopisz skan do dziennika. Bez ``product_size`` = kod nieznany."""
    result = None
    if product_size is not None:
        product = product_size.product
        result = {
            "product_size_id": product_size.id,
            "name": product.name,
            "size": product_size.size or "",
            "color": product.color or "",
        }
    db.add(
        ScanLog(
            scan_type=_scan_type(stocktake_id),
            barcode=barcode,
            success=product_size is not None,
            result_data=json.dumps(result) if result else None,
            error_message=None if result else "Nie znaleziono produktu",
            user_id=user_id,
        )
    )


def register_scan(db, stocktake_id: int, product_size: ProductSize) -> StocktakeItem:
    """Dolicz sztuke. Pierwszy skan pozycji ustala jej punkt odniesienia."""
    item = (
        db.query(StocktakeItem)
        .filter_by(stocktake_id=stocktake_id, product_size_id=product_size.id)
        .with_for_update()
        .first()
    )
    if item is None:
        item = StocktakeItem(
            stocktake_id=stocktake_id,
            product_size_id=product_size.id,
            expected_qty=product_size.quantity,
            scanned_qty=0,
        )
        db.add(item)
    if not item.scanned_qty:
        item.expected_qty = product_size.quantity
    item.scanned_qty = (item.scanned_qty or 0) + 1
    return item


def pop_last_scan(db, stocktake_id: int) -> Optional[StocktakeItem]:
    """Cofnij ostatni skan z dziennika i zwroc jego pozycje."""
    log = (
        db.query(ScanLog)
        .filter_by(scan_type=_scan_type(stocktake_id), success=True)
        .order_by(ScanLog.id.desc())
        .first()
    )
    query = (
        db.query(StocktakeItem)
        .filter_by(stocktake_id=stocktake_id)
        .filter(StocktakeItem.scanned_qty > 0)
    )
    if log is not None:
        size_id = json.loads(log.result_data)["product_size_id"]
        item = query.filter_by(product_size_id=size_id).first()
        log.scan_type = f"{UNDONE_TYPE_PREFIX}{stocktake_id}"
    else:
        # Remanent sprzed dziennika skanow - znamy tylko czas ostatniego skanu.
        item = (
            query.filter(StocktakeItem.scanned_at.isnot(None))
            .order_by(StocktakeItem.scanned_at.desc())
            .first()
        )
    if item is not None:
        item.scanned_qty -= 1
    return item


def unknown_scans(db, stocktake_id: int) -> List[dict]:
    """Nieznane kody z liczba prob, najnowsze na gorze."""
    rows = (
        db.query(ScanLog.barcode, func.count(ScanLog.id))
        .filter_by(scan_type=_scan_type(stocktake_id), success=False)
        .group_by(ScanLog.barcode)
        .order_by(func.max(ScanLog.id).desc())
        .all()
    )
    return [{"barcode": barcode, "count": count} for barcode, count in rows]


def has_untracked_scans(db, stocktake: Stocktake) -> bool:
    """Czy remanent ma skany spoza dziennika (zaczety przed jego dodaniem).

    Takie pozycje maja punkt odniesienia z dnia otwarcia remanentu, wiec
    naniesienie roznicy dalo by bledne stany.
    """
    logged = (
        db.query(func.count(ScanLog.id))
        .filter_by(scan_type=_scan_type(stocktake.id), success=True)
        .scalar()
    )
    return sum(item.scanned_qty for item in stocktake.items) != logged


def refresh_unscanned(db, stocktake: Stocktake) -> None:
    """Przy zakonczeniu: aktualny stan dla nieskanowanych i dopisanie nowych."""
    by_size = {item.product_size_id: item for item in stocktake.items}
    for ps in db.query(ProductSize).all():
        # Rozmiar bez kodu tez ma trafic do raportu, jesli system widzi sztuki.
        if not ps.barcode and not ps.quantity and ps.id not in by_size:
            continue
        item = by_size.get(ps.id)
        if item is None:
            stocktake.items.append(
                StocktakeItem(
                    product_size_id=ps.id, expected_qty=ps.quantity, scanned_qty=0
                )
            )
        elif not item.scanned_qty:
            item.expected_qty = ps.quantity


def sold_waiting_for_packing(db, size_ids: Optional[Iterable[int]] = None) -> Dict[int, int]:
    """Sztuki sprzedane, ktore nie zeszly jeszcze ze stanu (rozmiar -> ilosc)."""
    packed = db.query(Sale.order_id).filter(Sale.order_id.isnot(None))
    rows = (
        db.query(OrderProduct.product_size_id, func.sum(OrderProduct.quantity))
        .filter(
            OrderProduct.product_size_id.isnot(None),
            OrderProduct.order_id.in_(order_ids_in_status(WAITING_FOR_PACKING)),
            ~OrderProduct.order_id.in_(packed),
        )
        .group_by(OrderProduct.product_size_id)
    )
    if size_ids is not None:
        rows = rows.filter(OrderProduct.product_size_id.in_(list(size_ids)))
    return {size_id: int(quantity or 0) for size_id, quantity in rows}


def _surplus_already_sold(db, item: StocktakeItem, ps: ProductSize, surplus: int) -> int:
    return min(surplus, stock_shortage.outstanding(db, ps, since=item.scanned_at))


def freeze_final(db, stocktake: Stocktake) -> None:
    """Zapisz stan koncowy i cene zakupu pozycji. Stanow magazynowych nie zmienia.

    Cena to biezaca srednia, a gdy system ma zero sztuk - ostatnia dostawa.
    """
    calculator = FinancialCalculator(db)
    waiting = sold_waiting_for_packing(db)
    for item in stocktake.items:
        ps = item.product_size or db.get(ProductSize, item.product_size_id)
        if ps is None:
            continue
        counted_difference = item.scanned_qty - item.expected_qty if item.scanned_qty else 0
        # Nadwyzka mogla zostac sprzedana po skanie, zanim weszla na stan.
        if counted_difference > 0:
            counted_difference -= _surplus_already_sold(db, item, ps, counted_difference)
        item.final_qty = max(
            (ps.quantity or 0) + counted_difference - waiting.get(item.product_size_id, 0), 0
        )
        if item.final_qty:
            cost = Decimal(calculator.get_purchase_cost_for_product(ps.product_id, ps.size))
            item.final_unit_cost = cost.quantize(TWOPLACES, rounding=ROUND_HALF_UP) or None


def protocol_rows(stocktake: Stocktake) -> List[dict]:
    """Pozycje protokolu: tylko to, co na koniec bylo na stanie."""
    rows = []
    for item in stocktake.items:
        if not item.final_qty:
            continue
        ps = item.product_size
        product = ps.product if ps else None
        cost = Decimal(str(item.final_unit_cost)) if item.final_unit_cost else None
        rows.append(
            {
                "product_name": product.name if product else "Nieznany",
                "color": (product.color if product else "") or "",
                "size": (ps.size if ps else "") or "",
                "barcode": (ps.barcode if ps else "") or "",
                "quantity": item.final_qty,
                "unit_cost": cost,
                "value": cost * item.final_qty if cost is not None else None,
            }
        )
    rows.sort(key=lambda r: (r["product_name"], r["color"], r["size"]))
    return rows


def report_rows(stocktake: Stocktake) -> List[dict]:
    """Wiersze raportu: rozbieznosci, potem nieskanowane, na koncu zgodne."""
    rows = []
    for item in stocktake.items:
        ps = item.product_size
        product = ps.product if ps else None
        diff = item.scanned_qty - item.expected_qty
        if diff == 0:
            status = "ok"
        elif not item.scanned_qty:
            status = "nieskanowany"
        else:
            status = "nadwyzka" if diff > 0 else "brak"
        rows.append(
            {
                "product_name": product.name if product else "Nieznany",
                "series": (product.series if product else "") or "",
                "category": category_of(ps),
                "color": (product.color if product else "") or "",
                "size": (ps.size if ps else "") or "",
                "barcode": (ps.barcode if ps else "") or "",
                "expected_qty": item.expected_qty,
                "scanned_qty": item.scanned_qty,
                "difference": diff,
                "status": status,
            }
        )
    order = {"brak": 0, "nadwyzka": 0, "nieskanowany": 1, "ok": 2}
    rows.sort(key=lambda r: (order[r["status"]], r["product_name"], r["color"], r["size"]))
    return rows


def unscanned_by_category(rows: Iterable[dict]) -> List[dict]:
    """Ile sztuk zniknie, gdy kategoria zostanie uznana za policzona w calosci."""
    groups: Dict[str, dict] = {}
    for row in rows:
        if row["status"] != "nieskanowany":
            continue
        group = groups.setdefault(
            row["category"], {"category": row["category"], "positions": 0, "quantity": 0}
        )
        group["positions"] += 1
        group["quantity"] += row["expected_qty"]
    return sorted(groups.values(), key=lambda g: g["category"])


def countable_products(db) -> List[dict]:
    """Lista do recznego doliczania sztuk, ktorych nie da sie zeskanowac."""
    options = []
    for ps in db.query(ProductSize).all():
        product = ps.product
        parts = [category_of(ps), product.series, product.color, ps.size]
        options.append({"id": ps.id, "label": " ".join(p for p in parts if p)})
    return sorted(options, key=lambda o: o["label"])


def apply_results(db, stocktake: Stocktake, complete_categories: Iterable[str]) -> dict:
    """Nanies roznice na biezace stany. Zwraca liczbe zmienionych i pominietych."""
    complete = set(complete_categories)
    updated = skipped = 0
    if all(item.final_qty is None for item in stocktake.items):
        freeze_final(db, stocktake)
    for item in stocktake.items:
        delta = item.scanned_qty - item.expected_qty
        if delta == 0:
            continue
        ps = (
            db.query(ProductSize)
            .filter_by(id=item.product_size_id)
            .with_for_update()
            .first()
        )
        if ps is None:
            continue
        if not item.scanned_qty and category_of(ps) not in complete:
            skipped += 1
            continue
        if not item.scanned_qty:
            item.final_qty = 0
        if delta > 0:
            delta -= stock_shortage.forgive(db, ps, limit=delta, since=item.scanned_at)
        # Przy zerowym stanie nie ma sredniej, wiec nadwyzka weszlaby za 0 zl.
        unit_price = item.final_unit_cost if delta > 0 and not ps.quantity else None
        old_qty, new_qty = apply_stock_adjustment(
            ps, delta=delta, unit_price=unit_price, reason="stocktake"
        )
        if new_qty != old_qty:
            updated += 1
    stocktake.status = "applied"
    if complete:
        note = "Policzone w calosci: " + ", ".join(sorted(complete))
        stocktake.notes = f"{stocktake.notes}\n{note}" if stocktake.notes else note
    logger.info(
        "[STOCKTAKE_APPLY] id=%s zmienione=%s pominiete_bez_skanu=%s kategorie=%s",
        stocktake.id,
        updated,
        skipped,
        sorted(complete),
    )
    return {"updated": updated, "skipped": skipped}


__all__ = [
    "MANUAL_BARCODE",
    "apply_results",
    "countable_products",
    "freeze_final",
    "has_untracked_scans",
    "pop_last_scan",
    "protocol_rows",
    "record_scan",
    "refresh_unscanned",
    "register_scan",
    "report_rows",
    "sold_waiting_for_packing",
    "unknown_scans",
    "unscanned_by_category",
]
