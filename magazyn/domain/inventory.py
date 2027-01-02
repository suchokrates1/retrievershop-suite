from __future__ import annotations

import logging
from decimal import Decimal
from typing import List

import pandas as pd

from ..constants import ALL_SIZES, SIZED_SIZES, UNIWERSALNY
from ..db import consume_stock, get_session, record_purchase, record_sale
from ..models.orders import Order, OrderProduct
from ..models.products import Product, ProductSize
from ..parsing import parse_product_info
from ..session_hooks import after_commit
from .offer_mapping import (
    MATCH_MANUAL,
    TRUSTED_MATCHES,
    resolve_item,
)
from .product_codes import extra_codes, find_size_by_code
from .products import _clean_barcode, _to_decimal, _to_int
from .sale_costs import sale_line_costs
from .stock_locks import lock_size, lock_sizes

logger = logging.getLogger(__name__)


def update_quantity(product_id: int, size: str, action: str):
    """Reczna korekta stanu o +/-1 dla rozmiaru (nie sprzedaz).

    Zwiekszenie idzie po biezacej sredniej cenie zakupu (neutralne dla
    sredniej), zmniejszenie zdejmuje proporcjonalny udzial wartosci. To
    korekta stanu, wiec NIE tworzy rekordu sprzedazy.
    """
    from ..services.stock_adjust import apply_stock_adjustment

    with get_session() as db:
        ps = lock_size(db, product_id, size)
        if not ps:
            logger.warning(
                "Product id %s size %s not found, quantity update skipped",
                product_id,
                size,
            )
            return
        if action == "increase":
            apply_stock_adjustment(ps, delta=1, reason="manual_increase")
        elif action == "decrease":
            if ps.quantity > 0:
                apply_stock_adjustment(ps, delta=-1, reason="manual_decrease")
            else:
                logger.warning(
                    "No stock to decrease for product_id=%s size=%s",
                    product_id,
                    size,
                )


def get_products_for_delivery():
    """Return list of products with id, name and color."""
    with get_session() as db:
        return db.query(Product.id, Product.name, Product.color).all()


def record_delivery(
    product_id: int,
    size: str,
    quantity: int,
    price: Decimal,
):
    """Record a delivery and update stock. Returns units already sold before it."""
    return record_purchase(product_id, size, quantity, price)


def export_rows():
    """Return rows used for Excel export."""
    with get_session() as db:
        rows = (
            db.query(
                Product.name,
                Product.color,
                ProductSize.barcode,
                ProductSize.size,
                ProductSize.quantity,
            )
            .join(
                ProductSize,
                Product.id == ProductSize.product_id,
                isouter=True,
            )
            .all()
        )
    return rows


def get_product_sizes():
    """Return all product sizes joined with product information."""
    with get_session() as db:
        return (
            db.query(
                ProductSize.id.label("ps_id"),
                Product.id.label("product_id"),
                Product.name,
                Product.color,
                ProductSize.size,
                ProductSize.barcode,
                Product.category,
                Product.series,
            )
            .join(Product, ProductSize.product_id == Product.id)
            .all()
        )


def get_extra_codes() -> dict[str, int]:
    """Dodatkowe kody kreskowe: kod -> id rozmiaru."""
    with get_session() as db:
        return extra_codes(db)


def get_product_size_by_barcode(barcode: str):
    """Find ProductSize by EAN/barcode."""
    if not barcode:
        return None
    with get_session() as db:
        found = find_size_by_code(db, barcode)
        if found is None:
            return None
        return (
            db.query(
                ProductSize.id.label("ps_id"),
                Product.id.label("product_id"),
                Product.name,
                Product.color,
                ProductSize.size,
                ProductSize.barcode,
            )
            .join(Product, ProductSize.product_id == Product.id)
            .filter(ProductSize.id == found.id)
            .first()
        )


def import_from_dataframe(df: pd.DataFrame):
    """Import products from a pandas DataFrame.

    Kolumna, ktorej nie ma w pliku, niczego nie zmienia. Plik bez nazwy, koloru
    albo bez zadnej kolumny rozmiaru jest odrzucany, zanim cokolwiek zapisze.
    """
    from ..services.stock_adjust import apply_stock_adjustment

    missing = [column for column in ("Nazwa", "Kolor") if column not in df.columns]
    size_columns = [f"{kind} ({size})" for size in ALL_SIZES for kind in ("Ilość", "Barcode")]
    if missing or not any(column in df.columns for column in size_columns):
        needed = ", ".join(missing) or "Ilość (rozmiar) lub Barcode (rozmiar)"
        raise ValueError(f"W pliku brakuje kolumn: {needed}. Nic nie zaimportowano.")

    with get_session() as db:
        for _, row in df.iterrows():
            name = row["Nazwa"]
            color = row["Kolor"]
            product = db.query(Product).filter_by(name=name, color=color).first()
            if not product:
                product = Product(name=name, color=color)
                db.add(product)
                db.flush()
            quantities = {
                size: _to_int(row.get(f"Ilość ({size})", 0))
                for size in ALL_SIZES
            }
            barcodes = {
                size: _clean_barcode(row.get(f"Barcode ({size})"))
                for size in ALL_SIZES
            }
            universal_active = bool(quantities[UNIWERSALNY]) or bool(barcodes[UNIWERSALNY])
            sized_active = any(
                bool(quantities[size]) or bool(barcodes[size]) for size in SIZED_SIZES
            )
            if universal_active and sized_active:
                raise ValueError(
                    f"Import produktu {name!r}: jednocześnie podano Uniwersalny i rozmiary XS–3XL."
                )
            product.sizing_mode = "universal" if universal_active else "sized"
            for size in [UNIWERSALNY] if universal_active else SIZED_SIZES:
                has_quantity = f"Ilość ({size})" in row.index
                has_barcode = f"Barcode ({size})" in row.index
                if not has_quantity and not has_barcode:
                    continue
                ps = lock_size(db, product.id, size)
                if not ps:
                    ps = ProductSize(product_id=product.id, size=size, quantity=0)
                    db.add(ps)
                    db.flush()
                if has_barcode:
                    ps.barcode = barcodes[size]
                if has_quantity and not pd.isna(row[f"Ilość ({size})"]):
                    apply_stock_adjustment(ps, set_to=quantities[size], reason="excel_import")


def consume_order_stock(products: List[dict], order_id: str | None = None, *, db=None):
    """Zdejmij ze stanu wszystkie pozycje zamowienia w jednej transakcji.

    Blad jednej pozycji cofa cale zamowienie. Sprzedaze dostaja ``order_id``,
    zeby zwrot oddal towar po koszcie z chwili sprzedazy.

    Rozmiar bierze z pewnego dopasowania pozycji (``match_source``) albo z
    ``resolve_item``. Sam tytul nie wystarcza: taka pozycja konczy sie alertem.
    """
    if db is None:
        with get_session() as db:
            return consume_order_stock(products, order_id, db=db)

    items = [(item, _quantity(item)) for item in products or []]
    lines = [(item, qty, _resolve_size(db, item)) for item, qty in items if qty > 0]
    lock_sizes(db, [size.id for _, _, size in lines if size])
    order = db.get(Order, order_id) if order_id else None

    unmatched: List[str] = []
    for index, (item, qty, size) in enumerate(lines):
        if size is None:
            logger.warning("Unable to match product for order item: %s", item)
            unmatched.append(f"{item.get('name') or item.get('ean') or '?'} x{qty}")
            _record_unknown_sale(db, item, qty, order_id)
            continue
        costs = sale_line_costs(
            db,
            order,
            _to_decimal(item.get("price_brutto", 0)),
            qty,
            commission_fee=item.get("commission_fee"),
            first_line=index == 0,
        )
        consume_stock(
            size.product_id,
            size.size,
            qty,
            sale_price=costs.sale_price,
            shipping_cost=costs.shipping_cost,
            commission_fee=costs.commission_fee,
            order_id=order_id,
            session=db,
        )

    if unmatched:
        after_commit(db, lambda: _alert_unmatched(order_id, unmatched))


def _quantity(item: dict) -> int:
    try:
        return _to_int(item.get("quantity", 0))
    except Exception:
        return 0


def _resolve_size(db, item: dict):
    size = None
    if item.get("product_size_id") and item.get("match_source") in TRUSTED_MATCHES:
        size = db.get(ProductSize, item["product_size_id"])
    return size or resolve_item(db, item).product_size


def _record_unknown_sale(db, item: dict, quantity: int, order_id: str | None) -> None:
    placeholder = db.query(Product).filter_by(name="Unknown").first()
    if not placeholder:
        placeholder = Product(name="Unknown", color="")
        db.add(placeholder)
        db.flush()
    _name, size, _color = parse_product_info(item)
    record_sale(db, placeholder.id, size or "", quantity, order_id=order_id)


def _alert_unmatched(order_id: str | None, names: List[str]) -> None:
    """Sprzedaz bez zdjecia stanu nie moze przejsc niezauwazona."""
    from ..notifications import send_messenger

    try:
        send_messenger(
            f"[STAN NIE ZDJETY] Zamowienie {order_id or '-'}\n"
            f"Nie rozpoznano produktu: {', '.join(names)}\n"
            "Zdejmij te sztuki ze stanu recznie i oznacz na ekranie Potwierdzanie ofert."
        )
    except Exception:
        logger.exception("Nie wyslano alertu o niezdjetym stanie dla %s", order_id)


FULFILLMENT_STATUSES = frozenset(
    {"spakowano", "wyslano", "w_transporcie", "w_punkcie", "dostarczono"}
)


def _refresh_item_match(db, row) -> None:
    """Dopasuj pozycje od nowa tuz przed zdjeciem stanu.

    Rozmiar zapisany przy pobraniu zamowienia mogl pochodzic z tytulu albo
    oferte potwierdzono pozniej z innym rozmiarem. Reczna zmiana zostaje.
    """
    if row.match_source == MATCH_MANUAL and row.product_size_id:
        return
    if row.match_source is None and _is_legacy_manual_edit(db, row):
        row.match_source = MATCH_MANUAL
        return
    match = resolve_item(
        db,
        {"auction_id": row.auction_id, "sku": row.sku, "ean": row.ean, "name": row.name},
    )
    row.product_size_id = match.product_size.id if match.product_size else None
    row.match_source = match.source


def _is_legacy_manual_edit(db, row) -> bool:
    """Zamiana wariantu sprzed ``match_source`` wpisywala nazwe z magazynu."""
    if not row.product_size_id or not row.order or not row.order.items_locally_edited:
        return False
    ps = db.get(ProductSize, row.product_size_id)
    if ps is None or ps.product is None:
        return False
    parts = [ps.product.name, ps.product.color, ps.size]
    return (row.name or "") == " ".join(part for part in parts if part)


def ensure_fulfilled_order_sale(order_id: str) -> bool:
    """Zdejmij stan raz, gdy zamówienie jest spakowane albo wysłane.

    Wydruk sam tego nie robi. Jeśli sprzedaż dla zamówienia już jest
    (także historyczna, z czasu gdy schodziła przy druku), nic nie dopisuj.
    Blokada zamówienia ustawia dwa równoległe wywołania w kolejce.
    """
    from ..models.products import Sale

    with get_session() as db:
        db.query(Order.order_id).filter(Order.order_id == order_id).with_for_update().first()
        if db.query(Sale.id).filter(Sale.order_id == order_id, Sale.quantity > 0).first():
            return False
        rows = (
            db.query(OrderProduct)
            .filter(OrderProduct.order_id == order_id)
            .order_by(OrderProduct.id)
            .all()
        )
        for row in rows:
            _refresh_item_match(db, row)
        db.flush()
        consume_order_stock(
            [
                {
                    "quantity": row.quantity,
                    "ean": row.ean,
                    "sku": row.sku,
                    "name": row.name,
                    "price_brutto": row.price_brutto,
                    "product_size_id": row.product_size_id,
                    "match_source": row.match_source,
                    "auction_id": row.auction_id,
                }
                for row in rows
            ],
            order_id,
            db=db,
        )
        return bool(rows)


__all__ = [
    "update_quantity",
    "get_products_for_delivery",
    "record_delivery",
    "export_rows",
    "get_product_sizes",
    "import_from_dataframe",
    "consume_order_stock",
    "ensure_fulfilled_order_sale",
    "FULFILLMENT_STATUSES",
]
