"""Skrocone nazwy produktow: jedno zrodlo dla ekranu i odczytu glosowego.

Format: rodzaj, seria, rozmiar, kolor, np. "Szelki Premium S czerwone",
"Smycz Active M granatowa", "Pas czarny". Skrot zawsze zaczyna sie od rodzaju
produktu, bo sama seria ("Premium czarny") pasuje do kilku roznych rzeczy.
"""

from __future__ import annotations

from typing import Any, Optional

MASCULINE = "m"
FEMININE = "f"
PLURAL = "pl"

# kategoria w bazie -> (rodzaj w skrocie, rodzaj gramatyczny koloru)
_CATEGORIES = {
    "szelki": ("Szelki", PLURAL),
    "smycz": ("Smycz", FEMININE),
    "obroża": ("Obroża", FEMININE),
    "saszetki": ("Saszetka", FEMININE),
    "saszetka": ("Saszetka", FEMININE),
    "kamizelka": ("Kamizelka", FEMININE),
    "linka": ("Linka", FEMININE),
    "amortyzator": ("Amortyzator", MASCULINE),
    "kapok": ("Kapok", MASCULINE),
    # Sam "Pas" to pas samochodowy, trekkingowy rozpoznajemy po "Trek Go".
    "pas samochodowy": ("Pas", MASCULINE),
    "pas bezpieczeństwa": ("Pas", MASCULINE),
    "pas trekkingowy": ("Pas", MASCULINE),
}

# (kategoria, seria) -> seria w skrocie. Pusta, gdy rodzaj ma tylko jedna serie.
# Serie spoza listy zostaja bez zmian.
_SERIES = {
    ("szelki", "front line premium"): "Premium",
    ("szelki", "front line premium cordura"): "Premium Cordura",
    ("szelki", "front line cordura"): "Cordura",
    ("smycz", "active pro+"): "Active Pro",
    ("pas samochodowy", "premium"): "",
    ("pas bezpieczeństwa", "premium"): "",
    ("amortyzator", "premium"): "",
    ("kapok", "dive"): "",
    ("kamizelka", "chłodząca"): "",
}

_COLOR_NOUNS = {
    "fiolet": "fioletowy",
    "róż": "różowy",
    "zieleń": "zielony",
    "pomarańcz": "pomarańczowy",
}
_COLOR_ENDINGS = ("ie", "y", "a", "e", "i")
_INVARIABLE_COLORS = {"khaki"}


def _key(value: Optional[str]) -> str:
    return " ".join(str(value or "").split()).lower()


def inflect_color(color: Optional[str], gender: Optional[str]) -> str:
    """Kolor malymi literami, dopasowany do rodzaju ("Czarny" -> "czarne")."""
    value = _key(color)
    value = _COLOR_NOUNS.get(value, value)
    if gender is None or " " in value or "-" in value or value in _INVARIABLE_COLORS:
        return value
    for ending in _COLOR_ENDINGS:
        if value.endswith(ending) and len(value) > len(ending) + 2:
            stem = value[: -len(ending)]
            break
    else:
        return value
    soft = stem.endswith(("k", "g"))
    if gender == FEMININE:
        return f"{stem}a"
    if gender == PLURAL:
        return f"{stem}ie" if soft else f"{stem}e"
    return f"{stem}i" if soft else f"{stem}y"


def short_product_name(
    category: Optional[str],
    series: Optional[str],
    color: Optional[str],
    size: Optional[str] = None,
    *,
    fallback: Optional[str] = None,
) -> str:
    """Skrocona nazwa wariantu do pokazania i odczytania."""
    category_key = _key(category)
    label, gender = _CATEGORIES.get(category_key, ((category or "").strip(), None))
    series_text = (series or "").strip()
    series_text = _SERIES.get((category_key, _key(series)), series_text)
    size_text = "" if _key(size) == "uniwersalny" else (size or "").strip()
    if not label and not series_text:
        label = (fallback or "").strip() or "Produkt"
    parts = (label, series_text, size_text, inflect_color(color, gender))
    return " ".join(part for part in parts if part)


def size_short_name(product_size: Any) -> str:
    """Skrocona nazwa dla obiektu ``ProductSize``."""
    product = product_size.product
    if product is None:
        return "Produkt"
    return short_product_name(
        product.category,
        product.series,
        product.color,
        product_size.size,
        fallback=product.name,
    )


__all__ = ["inflect_color", "short_product_name", "size_short_name"]
