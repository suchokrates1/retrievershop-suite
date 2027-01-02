"""Podpowiedz rozmiaru z nazwy produktu.

Sluzy tylko do powiazania oferty, ktore ktos potwierdza. Stan schodzi
z dopasowania z ``domain.offer_mapping.resolve_item``.
"""

from __future__ import annotations

import re
from typing import Callable, Iterable, Optional

from sqlalchemy import func

from ..constants import normalize_size_token, resolve_product_alias
from ..models.products import Product, ProductSize
from .catalog import CATEGORY_KEYS, category_key, color_key, fold


def _series_from_name(name: str) -> str:
    match = re.search(r"Truelove\s+(.+)", name, re.IGNORECASE)
    if match:
        return fold(match.group(1)).strip()
    plain = fold(name)
    return "premium" if "amortyzator" in plain and "smyczy" in plain else ""


def _name_keys(*names: Optional[str]) -> set[str]:
    return {
        fold(variant).strip()
        for name in names if name
        for variant in (name, resolve_product_alias(name))
    }


def _same_name(product: Product, keys: set[str]) -> bool:
    return bool(keys & _name_keys(product.name, product._name))


def _category_conflict(name: str, product: Product) -> bool:
    """Nazwa i produkt maja rozne, znane kategorie.

    Bez tego sama seria ("Premium", "Active") laczyla pas samochodowy z
    amortyzatorem, a obroze z szelkami.
    """
    plain = fold(name)
    wanted = next((key for key in CATEGORY_KEYS if plain.startswith(key)), "")
    category = category_key(product.category)
    if not wanted or category not in CATEGORY_KEYS:
        return False
    # Linki treningowe sa w ofertach nazywane smyczami.
    return wanted != category and (wanted, category) != ("smycz", "linka")


def _is_phantom(product_size: ProductSize) -> bool:
    """Stary wiersz "Uniwersalny" przy produkcie, ktory ma rozmiary."""
    return (
        product_size.size.upper() == "UNIWERSALNY"
        and product_size.product.sizing_mode == "sized"
    )


def _only(matches: Iterable[ProductSize]) -> Optional[ProductSize]:
    found = list(matches)
    return found[0] if len(found) == 1 else None


def _sizes(db, size: str, color: str, *criteria) -> list[ProductSize]:
    """Rozmiary w danym kolorze; bez koloru we wszystkich."""
    query = db.query(ProductSize).join(Product).filter(*criteria)
    if size:
        query = query.filter(func.upper(ProductSize.size) == size.upper())
    rows = query.order_by(ProductSize.id).all()
    return [ps for ps in rows if not color or color_key(ps.product.color) == color]


def match_product_to_warehouse(db, name: str, color: str, size: str) -> Optional[ProductSize]:
    wanted_color = color_key(color)
    wanted_size = normalize_size_token(size) or size
    names = _name_keys(name)
    fitting = [
        ps for ps in _sizes(db, wanted_size, wanted_color)
        if not _category_conflict(name, ps.product) and not _is_phantom(ps)
    ]

    def pick(accept: Callable[[Product], bool]) -> Optional[ProductSize]:
        matches = [ps for ps in fitting if accept(ps.product)]
        # Bez koloru pierwszy z brzegu to zgadywanie: bierz tylko jednoznaczny.
        return matches[0] if matches and (wanted_color or len(matches) == 1) else None

    found = pick(lambda product: _same_name(product, names))
    series = _series_from_name(name)
    if not found and series:
        found = pick(lambda product: fold(product.series) == series) or pick(
            lambda product: bool(product.series)
            and (fold(product.series) in series or series in fold(product.series))
        )
    if found or not wanted_color:
        return found or _pouch_size(db, names, wanted_color, wanted_size)
    return (
        _only_in_category(name, names, fitting)
        or _pouch_size(db, names, wanted_color, wanted_size)
        or _active_pro_size(db, names, wanted_color)
    )


def _only_in_category(name: str, names: set[str], fitting) -> Optional[ProductSize]:
    """Smycz i linka bez serii w tytule: wystarcza jedyna w tym kolorze."""
    if names & _name_keys("Smycz dla psa Truelove"):
        category = "smycz"
    elif name.startswith("Linka dla psa"):
        category = "linka"
    else:
        return None
    return _only(ps for ps in fitting if category_key(ps.product.category) == category)


def _pouch_size(db, names: set[str], color: str, size: str) -> Optional[ProductSize]:
    """Saszetki Standard sa w magazynie tylko w rozmiarze M."""
    if size.upper() != "UNIWERSALNY" or not names & _name_keys("Saszetki dla psa Truelove Standard"):
        return None
    return next((ps for ps in _sizes(db, "M", color) if _same_name(ps.product, names)), None)


def _active_pro_size(db, names: set[str], color: str) -> Optional[ProductSize]:
    """Smycz Active Pro+ nie ma rozmiaru w tytule."""
    if not names & _name_keys("Smycz dla psa Truelove Active Pro+"):
        return None
    sizes = _sizes(db, "", color, Product.series == "Active Pro+")
    return _only(sizes) or next(
        (
            found for wanted in ("L", "M", "S")
            if (found := _only(ps for ps in sizes if ps.size.upper() == wanted))
        ),
        None,
    )


__all__ = ["match_product_to_warehouse"]
