"""Przywracanie stanow magazynowych po otrzymaniu zwrotu."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable, Dict, Optional

from ..db import TWOPLACES, get_session
from ..domain.offer_mapping import is_confirmed
from ..domain.product_codes import find_size_by_code
from ..domain.returns import (
    RETURN_STATUS_COMPLETED,
    RETURN_STATUS_DELIVERED,
    RETURN_STATUS_IN_TRANSIT,
    RETURN_STATUS_NOT_COLLECTED,
    RETURN_STATUS_PENDING,
)
from ..domain.stock_locks import lock_sizes
from ..models.allegro import AllegroOffer
from ..models.orders import Order, OrderProduct
from ..models.products import ProductSize, Sale
from ..models.returns import Return, ReturnStatusLog
from ..notifications import send_messenger

logger = logging.getLogger(__name__)

# Od tej daty kazda sprzedaz ma ``Sale.order_id``. Brak sprzedazy przy nowszym
# zamowieniu znaczy, ze stan nigdy nie zszedl, a nie ze brakuje danych.
SALES_LINKED_SINCE = datetime(2026, 7, 4)


def _predates_linked_sales(db, order_id: Optional[str]) -> bool:
    if not order_id:
        return True
    order = db.query(Order).filter(Order.order_id == order_id).first()
    return order is None or (
        order.created_at is not None and order.created_at < SALES_LINKED_SINCE
    )


def _add_return_status_log(db, return_id: int, status: str, notes: str = None) -> None:
    db.add(ReturnStatusLog(return_id=return_id, status=status, notes=notes))


def _offer_id_from_return_item(item: dict) -> Optional[str]:
    raw = item.get("offerId") or item.get("offer_id") or item.get("auction_id")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _product_size_by_id(db, product_size_id) -> Optional[ProductSize]:
    if not product_size_id:
        return None
    return db.query(ProductSize).filter(ProductSize.id == product_size_id).first()


def _find_product_size_for_return_item(db, return_record: Return, item: dict) -> Optional[ProductSize]:
    """Dopasuj pozycje zwrotu do rozmiaru.

    EAN na pozycjach Allegro bywa pusty. Porownanie ``ean IS NULL`` bralo wtedy
    pierwszy wiersz zamowienia i obie rozne sztuki wracaly na ten sam rozmiar.
    """
    product_size = _product_size_by_id(db, item.get("product_size_id"))
    if product_size:
        return product_size

    ean = (item.get("ean") or "").strip()
    if ean:
        product_size = find_size_by_code(db, ean)
        if product_size:
            return product_size

    if not return_record.order_id:
        return None

    offer_id = _offer_id_from_return_item(item)
    if offer_id:
        order_product = (
            db.query(OrderProduct)
            .filter(
                OrderProduct.order_id == return_record.order_id,
                OrderProduct.auction_id == offer_id,
            )
            .first()
        )
        if order_product and order_product.product_size_id:
            product_size = _product_size_by_id(db, order_product.product_size_id)
            if product_size:
                logger.info(
                    "Znaleziono ProductSize przez oferte %s -> %s",
                    offer_id,
                    product_size.id,
                )
                return product_size

        allegro_offer = (
            db.query(AllegroOffer).filter(AllegroOffer.offer_id == offer_id).first()
        )
        if is_confirmed(allegro_offer):
            product_size = _product_size_by_id(db, allegro_offer.product_size_id)
            if product_size:
                logger.info(
                    "Znaleziono ProductSize przez AllegroOffer %s -> %s",
                    offer_id,
                    product_size.id,
                )
                return product_size

    name = (item.get("name") or "").strip()
    if name:
        named = (
            db.query(OrderProduct)
            .filter(
                OrderProduct.order_id == return_record.order_id,
                OrderProduct.name == name,
                OrderProduct.product_size_id.isnot(None),
            )
            .all()
        )
        if len(named) == 1:
            return _product_size_by_id(db, named[0].product_size_id)

    return None


def _restore_stock_for_return_item(
    db,
    order_id: Optional[str],
    product_size: ProductSize,
    quantity: int,
) -> int:
    """Zwroc ``quantity`` sztuk na stan i odtworz ich wartosc (``stock_value``).

    Sztuki powiazane ze sprzedaza danego zamowienia wracaja po SWOIM koszcie
    zakupu (``Sale.purchase_cost`` z chwili sprzedazy) - dzieki temu przy
    ponownej sprzedazy zejda po tej samej cenie, a srednia magazynu nie
    zostaje zaklamana. ``Sale.quantity_returned`` chroni przed zwrotem wiekszej
    liczby sztuk niz sprzedano (czesciowe / powtorzone zwroty tego samego
    zamowienia).

    Reszta wraca po BIEZACEJ sredniej tylko dla zamowien sprzed wdrozenia
    ``order_id``. Przy nowszych brak sprzedazy oznacza, ze sztuka nie zeszla ze
    stanu (anulacja przed wysylka, nierozpoznany produkt, powtorzony zwrot), wiec
    dodanie jej zawyzyloby magazyn.

    Zwraca ile sztuk faktycznie wrocilo na stan.
    """
    if quantity <= 0:
        return 0

    lock_sizes(db, [product_size.id])
    remaining = quantity
    restored = 0

    if order_id:
        sales = (
            db.query(Sale)
            .filter(
                Sale.order_id == order_id,
                Sale.product_id == product_size.product_id,
                Sale.size == product_size.size,
            )
            .order_by(Sale.id.asc())
            .populate_existing()
            .with_for_update()
            .all()
        )
        for sale in sales:
            if remaining <= 0:
                break
            sold = sale.quantity or 0
            available = sold - (sale.quantity_returned or 0)
            if available <= 0:
                continue
            take = min(available, remaining)
            unit_cost = (
                Decimal(str(sale.purchase_cost or 0)) / Decimal(sold)
                if sold
                else Decimal("0")
            )
            # Sztuka sprzedana przed wpisaniem dostawy nie zeszla ze stanu:
            # zwrot znosi brak, a na stan wejdzie dopiero z ta dostawa.
            never_taken = min(take, sale.quantity_short or 0)
            sale.quantity_short = (sale.quantity_short or 0) - never_taken
            back = take - never_taken
            add_value = (unit_cost * Decimal(back)).quantize(
                TWOPLACES, rounding=ROUND_HALF_UP
            )
            product_size.quantity = (product_size.quantity or 0) + back
            product_size.stock_value = Decimal(str(product_size.stock_value or 0)) + add_value
            sale.quantity_returned = (sale.quantity_returned or 0) + take
            remaining -= take
            restored += take

    if remaining > 0 and _predates_linked_sales(db, order_id):
        avg = (
            Decimal(str(product_size.stock_value or 0)) / Decimal(product_size.quantity)
            if product_size.quantity
            else Decimal("0")
        )
        add_value = (avg * Decimal(remaining)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
        product_size.quantity = (product_size.quantity or 0) + remaining
        product_size.stock_value = Decimal(str(product_size.stock_value or 0)) + add_value
        restored += remaining

    return restored


def restore_stock_for_return(
    return_id: int,
    *,
    accept_pending_as_delivered: bool = False,
    send_message: Callable[[str], bool] = send_messenger,
    log: Optional[logging.Logger] = None,
) -> bool:
    """Przywroc stan magazynowy dla dostarczonego zwrotu."""
    active_logger = log or logger

    with get_session() as db:
        return_record = (
            db.query(Return).filter(Return.id == return_id).with_for_update().first()
        )

        if not return_record:
            active_logger.error("Zwrot #%s nie istnieje", return_id)
            return False

        if return_record.stock_restored:
            active_logger.info("Stan dla zwrotu #%s juz zostal przywrocony", return_id)
            return True

        if accept_pending_as_delivered and return_record.status in [
            RETURN_STATUS_PENDING,
            RETURN_STATUS_IN_TRANSIT,
        ]:
            return_record.status = RETURN_STATUS_DELIVERED
            _add_return_status_log(
                db,
                return_record.id,
                RETURN_STATUS_DELIVERED,
                "Przywrocenie stanu automatycznie uznalo zwrot za odebrany",
            )

        if return_record.status not in [
            RETURN_STATUS_DELIVERED,
            RETURN_STATUS_NOT_COLLECTED,
            RETURN_STATUS_COMPLETED,
        ]:
            active_logger.warning(
                "Zwrot #%s nie jest w statusie delivered/not_collected - nie mozna przywrocic stanu",
                return_id,
            )
            return False

        try:
            items = json.loads(return_record.items_json) if return_record.items_json else []
            restored_items = []
            for item in items:
                quantity = item.get("quantity", 1)
                product_size = _find_product_size_for_return_item(db, return_record, item)

                if product_size:
                    old_qty = product_size.quantity or 0
                    restored = _restore_stock_for_return_item(
                        db, return_record.order_id, product_size, quantity
                    )
                    entry = f"{item.get('name', 'Produkt')} +{restored} (bylo: {old_qty})"
                    if restored < quantity:
                        entry += f" - {quantity - restored} szt. nie zeszlo wczesniej ze stanu"
                    restored_items.append(entry)
                    active_logger.info(
                        "Przywrocono stan: %s +%s z %s (teraz: %s)",
                        product_size.barcode,
                        restored,
                        quantity,
                        product_size.quantity,
                    )
                    if restored < quantity:
                        active_logger.warning(
                            "Zwrot #%s: %s z %s szt. produktu %s bez sprzedazy - "
                            "stan nie zostal zdjety, wiec nie jest przywracany",
                            return_id,
                            quantity - restored,
                            quantity,
                            product_size.barcode,
                        )
                else:
                    active_logger.warning(
                        "Nie znaleziono produktu EAN=%s, product_size_id=%s, offerId=%s",
                        item.get("ean"),
                        item.get("product_size_id"),
                        item.get("offerId") or item.get("offer_id") or item.get("auction_id"),
                    )

            if not restored_items:
                active_logger.warning("Nie znaleziono produktow do przywrocenia dla zwrotu #%s", return_id)
                return False

            return_record.stock_restored = True
            _add_return_status_log(
                db,
                return_record.id,
                return_record.status,
                f"Przywrocono stan: {', '.join(restored_items)}",
            )
            db.commit()

            message = (
                f"[STAN PRZYWROCONY] Zamowienie {return_record.order_id}\n"
                f"Przywrocono stan: {', '.join(restored_items)}"
            )
            try:
                send_message(message)
            except Exception:
                # Stan jest juz zapisany: brak wiadomosci nie jest bledem zwrotu.
                active_logger.exception("Nie wyslano wiadomosci o zwrocie #%s", return_id)

            active_logger.info("Zakonczono obsluge zwrotu #%s", return_id)
            return True
        except Exception as exc:
            active_logger.error("Blad przywracania stanu dla zwrotu #%s: %s", return_id, exc)
            db.rollback()
            return False


def process_delivered_returns(
    *,
    restore_stock: Callable[[int], bool] = restore_stock_for_return,
    log: Optional[logging.Logger] = None,
) -> Dict[str, int]:
    """Przetworz dostarczone zwroty i przywroc stany magazynowe."""
    active_logger = log or logger
    stats = {"processed": 0, "skipped": 0, "errors": 0}

    with get_session() as db:
        delivered_returns = db.query(Return).filter(
            Return.status.in_([RETURN_STATUS_DELIVERED, RETURN_STATUS_NOT_COLLECTED]),
            Return.stock_restored.is_(False),
        ).all()

        for return_record in delivered_returns:
            try:
                if restore_stock(return_record.id):
                    stats["processed"] += 1
                else:
                    stats["skipped"] += 1
            except Exception as exc:
                active_logger.error("Blad przetwarzania zwrotu #%s: %s", return_record.id, exc)
                stats["errors"] += 1

    return stats


__all__ = ["process_delivered_returns", "restore_stock_for_return"]