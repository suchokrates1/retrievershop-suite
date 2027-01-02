"""Dopasowanie pozycji faktur do wariantow produktow."""

from __future__ import annotations

import re

from magazyn.constants import SIZE_ALIASES
from magazyn.domain.catalog import (
    category_key,
    color_components,
    color_from_code,
    color_key,
    detect_category,
    detect_series,
    series_key,
)


def _parse_tiptop_sku(sku: str) -> dict:
    """Parse TipTop SKU to extract series, size, and color."""
    if not sku or not sku.startswith("TL-"):
        return {}

    parts = sku.split("-")
    if len(parts) < 4:
        return {}

    if len(parts) >= 5:
        color_code = parts[-1]
        size = parts[-2]
        series_parts = parts[2:-2]
    elif len(parts) == 4:
        color_code = ""
        size = parts[-1]
        series_parts = parts[2:-1]
    else:
        return {}

    size_upper = size.upper()
    return {
        "series": detect_series("-".join(series_parts)),
        "size": SIZE_ALIASES.get(size_upper, size_upper),
        "color": color_from_code(color_code),
        "color_code": color_code.upper() if color_code else "",
    }


def _same_category(product_size, category: str) -> bool:
    """Brak kategorii po jednej ze stron nie wyklucza."""
    other = getattr(product_size, "category", "") or detect_category(product_size.name)
    return not category or not other or category_key(category) == category_key(other)


def colors_match(first: str | None, second: str | None) -> bool:
    """Ten sam kolor albo skladnik dwukolorowego. Brak koloru nie wyklucza."""
    return (
        not first or not second
        or color_key(first) == color_key(second)
        or bool(color_components(first) & color_components(second))
    )


def _match_by_tiptop_sku(sku: str, ps_list, row_name: str = "") -> tuple:
    """Match product by parsing TipTop SKU and finding exact match."""
    parsed = _parse_tiptop_sku(sku)
    if not parsed or not parsed.get("series"):
        return None, None, None

    target_series = parsed["series"]
    target_size = parsed.get("size", "").upper()
    row_category = detect_category(row_name)

    for product_size in ps_list:
        if not _same_category(product_size, row_category):
            continue
        if series_key(detect_series(product_size.name)) != series_key(target_series):
            continue
        if (product_size.size or "").upper() != target_size:
            continue
        if not colors_match(parsed["color"], product_size.color):
            continue

        return product_size.ps_id, f"{product_size.name} ({product_size.color}) {product_size.size}", "sku"

    return None, None, None


def _normalize_name(name: str) -> set:
    """Extract key words from product name for fuzzy matching."""
    if not name:
        return set()
    name = name.lower()
    filler_words = {
        "dla", "psa", "psy", "kota", "kotów", "szelki", "smycz", "obroża",
        "profesjonalne", "profesjonalny", "guard", "pro", "plus",
        "z", "od", "do", "na", "w", "i", "a", "o", "ze", "bez",
        "odpinanym", "odpinany", "przodem", "przód", "tyłem", "tył",
        "nowy", "nowa", "nowe", "nowych", "model", "wersja", "typ",
        "mały", "mała", "małe", "duży", "duża", "duże", "średni", "średnia",
        "easy", "walk",
    }
    words = re.findall(r"[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ]+", name)
    return {word for word in words if word not in filler_words and len(word) > 2}


def _fuzzy_match_product(row_name: str, row_color: str, row_size: str, ps_list) -> tuple:
    """Try to fuzzy match a product based on name similarity."""
    if not row_name:
        return None, None, None

    row_size_upper = (row_size or "").upper().strip()
    row_key_words = _normalize_name(row_name)
    row_series = series_key(detect_series(row_name))
    row_category = detect_category(row_name)

    if not row_key_words:
        return None, None, None

    best_match = None
    best_score = 0

    for product_size in ps_list:
        ps_size_upper = (product_size.size or "").upper().strip()
        ps_series = series_key(detect_series(product_size.name))

        if not _same_category(product_size, row_category):
            continue
        if row_size_upper and ps_size_upper and row_size_upper != ps_size_upper:
            continue
        if row_series and ps_series and row_series != ps_series:
            continue
        if not colors_match(row_color, product_size.color):
            continue

        ps_key_words = _normalize_name(product_size.name)
        if not ps_key_words:
            continue

        common_words = row_key_words & ps_key_words
        if not common_words:
            continue

        total_words = len(row_key_words | ps_key_words)
        score = len(common_words) / total_words if total_words > 0 else 0
        if row_series and ps_series and row_series == ps_series:
            score += 0.5
        if "truelove" in row_key_words and "truelove" in ps_key_words:
            score += 0.2
        if row_size_upper and row_size_upper == ps_size_upper:
            score += 0.3

        if score > best_score and score >= 0.5:
            best_score = score
            best_match = product_size

    if best_match:
        return best_match.ps_id, f"{best_match.name} ({best_match.color}) {best_match.size}", "fuzzy"

    return None, None, None


__all__ = [
    "_fuzzy_match_product",
    "_match_by_tiptop_sku",
    "_normalize_name",
    "_parse_tiptop_sku",
    "colors_match",
]