"""Kwoty z roznych zrodel jako ``Decimal``."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

TWOPLACES = Decimal("0.01")
ZERO = Decimal("0")


def money(value: Any) -> Decimal:
    """Kwota do groszy. Brak wartosci to zero, a tekst bez liczby to blad."""
    return Decimal(str(value or 0)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def decimal_or(value: Any, default: Decimal = ZERO) -> Decimal:
    """Liczba bez zaokraglania, a gdy nie da sie jej odczytac, ``default``."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return default


def money_or(value: Any, default: Decimal = ZERO) -> Decimal:
    """Jak ``money``, ale dla braku lub blednej wartosci zwraca ``default``."""
    try:
        return Decimal(str(value)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return default


__all__ = ["TWOPLACES", "ZERO", "decimal_or", "money", "money_or"]
