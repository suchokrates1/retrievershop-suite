"""Synchronizacja danych zamówienia z payloadu integracji."""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable
from typing import Optional


from ..domain.offer_mapping import MATCH_MANUAL, resolve_item
from ..models.orders import Order, OrderProduct, OrderStatusLog
from ..models.products import Sale
from .offer_catalog import ensure_offer_known
from .order_status import add_order_status


logger = logging.getLogger(__name__)


def _merge_products(products_list: list[dict]) -> list[dict]:
    merged_products = {}
    for product in products_list:
        key = (
            str(product.get("auction_id") or "").strip(),
            str(product.get("ean") or "").strip(),
            str(product.get("sku") or "").strip(),
            str(product.get("name") or "").strip(),
            str(product.get("price_brutto") or "").strip(),
        )

        quantity = product.get("quantity", 1)
        try:
            quantity_int = int(quantity)
        except (TypeError, ValueError):
            quantity_int = 1

        if key not in merged_products:
            merged = dict(product)
            merged["quantity"] = max(1, quantity_int)
            merged_products[key] = merged
        else:
            merged_products[key]["quantity"] = (
                int(merged_products[key].get("quantity", 1)) + max(1, quantity_int)
            )

    return list(merged_products.values())


def _item_key(auction_id, name) -> tuple[str, str]:
    return str(auction_id or "").strip(), str(name or "").strip()


def _settled_matches(db, order_id: str) -> dict[tuple[str, str], tuple]:
    """Dopasowania ręczne oraz pozycje zamówienia, z którego stan już zszedł.

    Ponowna synchronizacja nie może ich zmienić: zwrot musi trafić na rozmiar,
    z którego zeszła sztuka.
    """
    sold = db.query(Sale.id).filter(Sale.order_id == order_id).first() is not None
    return {
        _item_key(item.auction_id, item.name): (item.product_size_id, item.match_source)
        for item in db.query(OrderProduct).filter(OrderProduct.order_id == order_id).all()
        if sold or item.match_source == MATCH_MANUAL
    }


def _alert_unresolved(order_id: str, items: list[str]) -> None:
    from ..notifications import send_messenger

    try:
        send_messenger(
            f"[DO WYJASNIENIA] Zamowienie {order_id}\n"
            + "\n".join(items)
            + "\nWskaz rozmiar na ekranie Potwierdzanie ofert przed spakowaniem."
        )
    except Exception:
        logger.exception("Nie wyslano alertu o niepewnej pozycji zamowienia %s", order_id)


_COPIED_FIELDS = (
    "external_order_id", "shop_order_id", "email", "phone", "user_login", "platform",
    "order_source_id", "order_status_id", "date_add", "date_confirmed", "date_in_status",
    "delivery_method_id", "delivery_price", "delivery_fullname", "delivery_company",
    "delivery_address", "delivery_city", "delivery_postcode", "delivery_country",
    "delivery_country_code", "delivery_point_id", "delivery_point_name",
    "delivery_point_address", "delivery_point_postcode", "delivery_point_city",
    "invoice_fullname", "invoice_company", "invoice_nip", "invoice_address", "invoice_city",
    "invoice_postcode", "invoice_country", "payment_method", "payment_done", "user_comments",
    "admin_comments", "delivery_package_module",
)
# Puste w danych z platformy nie kasuje tego, co juz wiemy o przesylce.
_KEPT_FIELDS = ("courier_code", "delivery_package_nr")


def _find_or_create_order(db, order_data: dict) -> tuple[Order, bool]:
    order_id = str(order_data.get("order_id"))
    external_id = order_data.get("external_order_id")
    order = db.query(Order).filter(Order.order_id == order_id).first()
    if not order and external_id:
        order = db.query(Order).filter(Order.external_order_id == external_id).first()
    if order:
        return order, False
    order = Order(order_id=order_id, customer_token=secrets.token_urlsafe(32))
    db.add(order)
    return order, True


def _copy_order_fields(order: Order, order_data: dict) -> None:
    for field in _COPIED_FIELDS:
        setattr(order, field, order_data.get(field))
    for field in _KEPT_FIELDS:
        if order_data.get(field):
            setattr(order, field, order_data[field])
    order.customer_name = order_data.get("customer") or order_data.get("delivery_fullname")
    order.delivery_method = order_data.get("shipping") or order_data.get("delivery_method")
    order.confirmed = order_data.get("confirmed", False)
    order.want_invoice = order_data.get("want_invoice") in ("1", True)
    order.currency = order_data.get("currency", "PLN")
    order.payment_method_cod = order_data.get("payment_method_cod") in ("1", True, 1)
    products = order_data.get("products", [])
    order.products_json = json.dumps(products) if products else None


def _set_cod_amount(order: Order, products: list[dict]) -> None:
    """Przy pobraniu kwota wplaty to wartosc paczki, bo nikt jeszcze nie zaplacil."""
    if not order.payment_method_cod or float(order.payment_done or 0) != 0:
        return
    order.payment_done = float(order.delivery_price or 0) + sum(
        float(product.get("price_brutto", 0)) * int(product.get("quantity", 1))
        for product in products
    )
    logger.info("Zamowienie COD %s: payment_done=%.2f", order.order_id, order.payment_done)


def _replace_order_products(db, order_id: str, products: list[dict]) -> list[str]:
    """Zapisz pozycje od nowa. Zwraca opisy tych bez produktu w magazynie."""
    unresolved: list[str] = []
    settled = _settled_matches(db, order_id)
    db.query(OrderProduct).filter(OrderProduct.order_id == order_id).delete(
        synchronize_session=False
    )
    for product in products:
        previous = settled.get(_item_key(product.get("auction_id"), product.get("name")))
        if previous is not None:
            product_size_id, match_source = previous
        else:
            if product.get("auction_id"):
                ensure_offer_known(
                    db,
                    product.get("auction_id"),
                    product.get("name") or "",
                    product.get("price_brutto"),
                )
            match = resolve_item(db, product)
            product_size_id = match.product_size.id if match.product_size else None
            match_source = match.source
            if match.product_size is None:
                logger.warning("NOT MATCHED: %s -> %s", product.get("name"), match.reason)
                unresolved.append(f"{product.get('name') or '-'}: {match.reason}")
        db.add(
            OrderProduct(
                order_id=order_id,
                order_product_id=product.get("order_product_id"),
                product_id=product.get("product_id"),
                variant_id=product.get("variant_id"),
                sku=product.get("sku"),
                ean=(product.get("ean") or "").strip() or None,
                name=product.get("name"),
                quantity=product.get("quantity", 1),
                price_brutto=product.get("price_brutto"),
                auction_id=product.get("auction_id"),
                attributes=product.get("attributes"),
                location=product.get("location"),
                product_size_id=product_size_id,
                match_source=match_source,
            )
        )
    return unresolved


def _refresh_profit(db, order: Order) -> None:
    try:
        from ..domain.financial import FinancialCalculator
        from ..settings_store import settings_store

        FinancialCalculator(db, settings_store).refresh_order_profit_cache(
            order, trace_label="sync-order"
        )
    except Exception as exc:
        logger.warning("Blad odswiezenia zysku zamowienia %s: %s", order.order_id, exc)


def _initial_status(order_data: dict) -> str:
    if order_data.get("platform") == "allegro" or not {
        "_allegro_status", "_allegro_fulfillment_status"
    }.isdisjoint(order_data):
        from ..allegro_api.orders import get_allegro_internal_status

        return get_allegro_internal_status(order_data)
    return "pobrano"


def sync_order_from_data(
    db,
    order_data: dict,
    *,
    add_status: Callable[..., Optional[OrderStatusLog]] = add_order_status,
) -> Order:
    """Utworz lub zaktualizuj zamowienie na podstawie danych z integracji."""
    order, is_new = _find_or_create_order(db, order_data)
    _copy_order_fields(order, order_data)
    products = _merge_products(order_data.get("products", []))
    _set_cod_amount(order, products)

    db.flush()
    db.query(Order.order_id).filter(Order.order_id == order.order_id).with_for_update().first()

    unresolved: list[str] = []
    if order.items_locally_edited:
        logger.info("Pozycje %s zmieniono recznie, zostaja bez zmian", order.order_id)
    else:
        unresolved = _replace_order_products(db, order.order_id, products)
    db.flush()
    _refresh_profit(db, order)

    if is_new:
        status = _initial_status(order_data)
        add_status(db, order.order_id, status, notes="Nowe zamowienie")
        if unresolved and status != "anulowano":
            _alert_unresolved(order.order_id, unresolved)
    return order


__all__ = ["sync_order_from_data"]