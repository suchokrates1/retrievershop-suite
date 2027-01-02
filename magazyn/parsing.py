from __future__ import annotations

import re

from .constants import (
    ALL_SIZES,
    SIZE_ALIASES,
    normalize_product_title_fragment,
    resolve_product_alias,
)
from .domain.catalog import color_of_word, detect_offer, fold, normalize_color

# Kanoniczne nazwy produktow bez wariantow rozmiarowych (jeden SKU / kolor).
_SINGLE_SIZE_NAME_PREFIXES = (
    "Amortyzator dla psa",
    "Pas samochodowy dla psa",
    "Pas trekkingowy dla psa",
)


def _is_single_size_product(detected_name: str) -> bool:
    """Czy wykryta nazwa produktu oznacza jeden rozmiar (Uniwersalny).

    Decyzja opiera sie na kategorii z ``_detect_product_name``, a nie na
    substringach w surowym tytule - np. smycz *z amortyzatorem* ma M/L.
    """
    if not detected_name:
        return False
    if detected_name.startswith(_SINGLE_SIZE_NAME_PREFIXES):
        return True
    # Smycz automatyczna (Handy) - jeden SKU na kolor.
    return (
        detected_name.startswith("Smycz dla psa")
        and " Handy" in detected_name
    )


def _detect_product_name(title: str) -> str:
    """Nazwa z tytulu oferty: kategoria i seria, np. "Obroża dla psa Truelove Lumen"."""
    category, series = detect_offer(normalize_product_title_fragment(title))
    return f"{category} dla psa Truelove {series}".strip() if category else ""


def parse_product_info(item: dict) -> tuple[str, str, str]:
    """Return product name, size and color from an order item."""
    if not item:
        return "", "", ""

    raw_name = item.get("name", "") or ""

    attr_size = ""
    attr_color = ""
    for attr in item.get("attributes", []):
        aname = (attr.get("name") or "").lower()
        if aname in {"rozmiar", "size"} and not attr_size:
            attr_size = attr.get("value", "")
        elif aname in {"kolor", "color"} and not attr_color:
            attr_color = attr.get("value", "")

    offer_name, offer_color, offer_size = parse_offer_title(raw_name)

    detected_name = _detect_product_name(raw_name)
    if detected_name:
        name = resolve_product_alias(detected_name)
    else:
        name = offer_name

    size = attr_size or offer_size
    color = normalize_color(attr_color or offer_color)

    return name, size, color


def parse_offer_title(title: str) -> tuple[str, str, str]:
    """Split an Allegro offer title into product name, color and size.

    Parameters
    ----------
    title:
        Raw title string fetched from Allegro.

    Returns
    -------
    tuple[str, str, str]
        ``(name, color, size)`` tuple where size defaults to ``"Uniwersalny"``
        when it could not be inferred from the title.
    """

    if not title:
        return "", "", "Uniwersalny"

    # Usun oznaczenia długości smyczy (np. "5 metrów") - nie są rozmiarem
    title = re.sub(r'\b\d+(?:[.,]\d+)?\s*metr\w*\b', '', title, flags=re.IGNORECASE).strip()

    words = [word for word in re.sub(r"[()]", " ", title).split() if word]
    size_lookup = {size.upper(): size for size in ALL_SIZES}
    for alias, canonical in SIZE_ALIASES.items():
        size_lookup[alias.upper()] = canonical

    color = ""
    size = ""

    cleaned_words: list[str] = []
    for word in words:
        cleaned_words.append(word.strip(",.;:!"))

    # Work on a copy so we can safely remove identified size/color tokens.
    remaining_words = cleaned_words.copy()

    for index in range(len(cleaned_words) - 1, -1, -1):
        word = cleaned_words[index]
        upper_word = word.upper()
        if not size and upper_word in size_lookup:
            size = size_lookup[upper_word]
            remaining_words.pop(index)
            continue
        if not color and (found := color_of_word(word)):
            color = found.capitalize()
            remaining_words.pop(index)

    detected_name = _detect_product_name(title)
    if detected_name:
        name = resolve_product_alias(detected_name)
    else:
        name = " ".join(remaining_words).strip()
        name = normalize_product_title_fragment(name)
        name = resolve_product_alias(name)

    if not size and "Active Pro+" in detected_name:
        # Oferty Active Pro+ podaja rozmiar tylko opisem psa.
        plain_title = fold(title)
        if "sredniego psa" in plain_title:
            size = "M"
        elif "duzego psa" in plain_title:
            size = "L"

    if not size:
        size = "Uniwersalny"

    if _is_single_size_product(detected_name or name):
        size = "Uniwersalny"

    return name, color, size
