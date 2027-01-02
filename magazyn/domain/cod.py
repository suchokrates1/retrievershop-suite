"""Zamowienia za pobraniem: jedna regula rozpoznawania i liczenia kwoty."""

from __future__ import annotations

import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable


def is_cod_order(payment_method_cod: Any, payment_method: Any) -> bool:
    """Pobranie wedlug znacznika albo nazwy platnosci."""
    if str(payment_method_cod or "").strip().lower() in {"1", "true", "t", "yes", "y"}:
        return True

    method = unicodedata.normalize("NFKD", str(payment_method or "").lower())
    method = method.encode("ascii", "ignore").decode("ascii")
    return any(token in method for token in ("pobran", "cod", "cash on delivery"))


def is_cod(order) -> bool:
    return is_cod_order(order.payment_method_cod, order.payment_method)


def order_sale_price(order, products: Iterable | None = None) -> Decimal:
    """Ile placi klient: przy pobraniu wartosc zamowienia, inaczej dokonana wplata."""
    if not is_cod(order):
        return Decimal(str(order.payment_done or 0))
    lines = order.products if products is None else products
    return sum(
        (Decimal(str(line.price_brutto or 0)) * line.quantity for line in lines),
        Decimal(str(order.delivery_price or 0)),
    )


def calculate_cod_amount(order_data: dict) -> Decimal:
    """Kwota pobrania z danych zamowienia: produkty i dostawa."""
    def amount(value: Any) -> Decimal:
        try:
            return Decimal(str(value or "0"))
        except (InvalidOperation, TypeError):
            return Decimal("0")

    total = amount(order_data.get("delivery_price"))
    for product in order_data.get("products", []):
        try:
            quantity = int(product.get("quantity") or 1)
        except (ValueError, TypeError):
            quantity = 1
        total += amount(product.get("price_brutto")) * quantity
    return total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


__all__ = ["calculate_cod_amount", "is_cod", "is_cod_order", "order_sale_price"]
