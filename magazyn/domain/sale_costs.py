"""Kwoty jednej linii sprzedazy: dla calej ilosci, nie dla sztuki."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from ..config import settings

TWOPLACES = Decimal("0.01")


@dataclass(frozen=True)
class SaleCosts:
    sale_price: Decimal
    shipping_cost: Decimal
    commission_fee: Decimal


def sale_line_costs(
    db,
    order,
    unit_price,
    quantity: int,
    *,
    commission_fee=None,
    first_line: bool = True,
) -> SaleCosts:
    """Cena, wysylka i prowizja pozycji wedlug platformy zamowienia.

    ``commission_fee`` to prowizja podana z gory dla calej linii.
    ``first_line``: stala oplata WooPayments jest raz na zamowienie.
    """
    from ..sales import calculate_shipping

    total = (Decimal(str(unit_price or 0)) * Decimal(quantity)).quantize(TWOPLACES, ROUND_HALF_UP)
    if commission_fee is None:
        commission_fee = _commission(order, total, first_line)
    return SaleCosts(
        sale_price=total,
        shipping_cost=Decimal(str(calculate_shipping(total, db=db))),
        commission_fee=Decimal(str(commission_fee)).quantize(TWOPLACES, ROUND_HALF_UP),
    )


def _commission(order, total: Decimal, first_line: bool) -> Decimal:
    from .order_platform import is_manual_order, is_woo_order

    if order is not None and is_manual_order(order):
        from .financial import FinancialCalculator

        # Prowizje reczna podano raz dla zamowienia.
        fee = FinancialCalculator.get_manual_order_fees(order)
        return fee if fee is not None and first_line else Decimal("0")
    if order is not None and is_woo_order(order):
        from ..woocommerce_api.payments import estimate_woo_payment_fee

        method = "cod" if getattr(order, "payment_method_cod", False) else getattr(
            order, "payment_method", None
        )
        fee = estimate_woo_payment_fee(total, method)
        return fee if first_line else fee - estimate_woo_payment_fee(Decimal("0"), method)
    return total * Decimal(str(settings.COMMISSION_ALLEGRO)) / Decimal("100")


__all__ = ["SaleCosts", "sale_line_costs"]
