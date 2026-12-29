from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import List

import pandas as pd

from ..config import settings
from ..constants import ALL_SIZES, SIZED_SIZES, UNIWERSALNY
from ..db import TWOPLACES, consume_stock, get_session, record_purchase, record_sale
from ..models.products import Product, ProductSize
from ..parsing import parse_product_info
from .offer_mapping import (
    MATCH_MANUAL,
    TRUSTED_MATCHES,
    resolve_item,
)
from .product_codes import extra_codes, find_size_by_code
from .products import _clean_barcode, _to_decimal, _to_int

logger = logging.getLogger(__name__)


def _calculate_shipping(amount: Decimal) -> Decimal:
    from ..sales import calculate_shipping

    return calculate_shipping(amount)


def update_quantity(product_id: int, size: str, action: str):
    """Reczna korekta stanu o +/-1 dla rozmiaru (nie sprzedaz).

    Zwiekszenie idzie po biezacej sredniej cenie zakupu (neutralne dla
    sredniej), zmniejszenie zdejmuje proporcjonalny udzial wartosci. To
    korekta stanu, wiec NIE tworzy rekordu sprzedazy.
    """
    from ..services.stock_adjust import apply_stock_adjustment

    with get_session() as db:
        ps = (
            db.query(ProductSize)
            .filter_by(product_id=product_id, size=size)
            .first()
        )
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
    """Import products from a pandas DataFrame."""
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
            allowed_sizes = [UNIWERSALNY] if universal_active else SIZED_SIZES
            for size in allowed_sizes:
                qty_col = f"Ilość ({size})"
                barcode_col = f"Barcode ({size})"
                quantity = _to_int(row.get(qty_col, 0))
                size_barcode = _clean_barcode(row.get(barcode_col))
                column_present = qty_col in row.index or barcode_col in row.index
                if quantity <= 0 and not size_barcode and not column_present:
                    continue
                ps = (
                    db.query(ProductSize)
                    .filter_by(product_id=product.id, size=size)
                    .first()
                )
                if not ps:
                    db.add(
                        ProductSize(
                            product_id=product.id,
                            size=size,
                            quantity=quantity,
                            barcode=size_barcode,
                        )
                    )
                else:
                    ps.quantity = quantity
                    ps.barcode = size_barcode


def consume_order_stock(products: List[dict], order_id: str | None = None):
    """Consume stock for products from a packed or shipped order.

    ``order_id`` jest przekazywany dalej do ``consume_stock``/``record_sale``,
    zeby powiazac powstale rekordy sprzedazy z konkretnym zamowieniem
    (realny koszt zakupu FIFO na stronie zamowienia + poprawny zwrot do
    oryginalnej partii).

    Rozmiar bierze z pewnego dopasowania pozycji (``match_source``) albo z
    ``resolve_item``. Sam tytul nie wystarcza: taka pozycja konczy sie alertem.
    """
    from .order_platform import is_woo_order

    woo_order = bool(order_id and is_woo_order(order_id))
    woo_fixed_applied = False
    unmatched: List[str] = []

    for item in products or []:
        try:
            qty = _to_int(item.get("quantity", 0))
        except Exception:
            qty = 0
        if qty <= 0:
            continue
        barcode = str(
            item.get("ean")
            or item.get("barcode")
            or item.get("sku")
            or ""
        ).strip()
        name, size, color = parse_product_info(item)
        price = _to_decimal(item.get("price_brutto", 0))
        shipping_cost = _calculate_shipping(price)
        # Uzyj pre-kalkulowanej prowizji z zamowienia recznego, jesli dostepna
        if "commission_fee" in item and item["commission_fee"] is not None:
            commission_fee = _to_decimal(item["commission_fee"])
        elif woo_order:
            from ..woocommerce_api.payments import (
                DEFAULT_CARD_FIXED,
                DEFAULT_CARD_PCT,
            )
            from ..settings_store import settings_store

            def _dec(key: str, default: Decimal) -> Decimal:
                raw = settings_store.get(key)
                if raw is None or raw == "":
                    return default
                try:
                    return Decimal(str(raw))
                except Exception:
                    return default

            pct = _dec("WOO_FEE_CARD_PCT", DEFAULT_CARD_PCT)
            fixed = _dec("WOO_FEE_CARD_FIXED", DEFAULT_CARD_FIXED)
            # % na każdej linii; stała opłata tylko raz (pierwsza linia)
            commission_fee = (price * pct / Decimal("100")).quantize(
                TWOPLACES, rounding=ROUND_HALF_UP
            )
            if not woo_fixed_applied:
                commission_fee = (commission_fee + fixed).quantize(
                    TWOPLACES, rounding=ROUND_HALF_UP
                )
                woo_fixed_applied = True
            if str(item.get("payment_method") or "").lower() in {"cod", "pobranie"}:
                commission_fee = Decimal("0.00")
        else:
            commission_fee = (
                price
                * Decimal(str(settings.COMMISSION_ALLEGRO))
                / Decimal("100")
            ).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
        size = size or None
        color = color or None

        with get_session() as db:
            ps = None
            if item.get("product_size_id") and item.get("match_source") in TRUSTED_MATCHES:
                ps = db.get(ProductSize, item["product_size_id"])
            if not ps:
                ps = resolve_item(db, item).product_size

            if ps:
                consume_stock(
                    ps.product_id,
                    ps.size,
                    qty,
                    sale_price=price,
                    shipping_cost=shipping_cost,
                    commission_fee=commission_fee,
                    order_id=order_id,
                )
                # Push Woo jest w consume_stock (maybe_push_woo_stock)
            else:
                logger.warning(
                    "Unable to match product for order item: %s", item
                )
                unmatched.append(f"{item.get('name') or barcode} x{qty}")
                placeholder = (
                    db.query(Product)
                    .filter_by(name="Unknown")
                    .first()
                )
                if not placeholder:
                    placeholder = Product(name="Unknown", color="")
                    db.add(placeholder)
                    db.flush()
                record_sale(
                    db,
                    placeholder.id,
                    size or "",
                    qty,
                    purchase_cost=Decimal("0.00"),
                    sale_price=Decimal("0.00"),
                    shipping_cost=Decimal("0.00"),
                    commission_fee=Decimal("0.00"),
                    order_id=order_id,
                )

    if unmatched:
        _alert_unmatched(order_id, unmatched)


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
    """
    from sqlalchemy import func

    from ..models.orders import OrderProduct
    from ..models.products import Sale

    with get_session() as db:
        sold = (
            db.query(func.coalesce(func.sum(Sale.quantity), 0))
            .filter(Sale.order_id == order_id)
            .scalar()
        )
        if int(sold or 0) > 0:
            return False
        rows = db.query(OrderProduct).filter(OrderProduct.order_id == order_id).all()
        for row in rows:
            _refresh_item_match(db, row)
        payload = [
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
        ]
    if not payload:
        return False
    consume_order_stock(payload, order_id=order_id)
    return True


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
