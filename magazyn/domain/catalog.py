"""Katalog slow magazynu: kolory, kategorie i serie.

Te same slowa rozpoznajemy w tytulach ofert, na fakturach i w kodach dostawcy,
wiec nowy kolor albo seria trafia tylko tutaj.
"""

from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple


def fold(value: str | None) -> str:
    """Male litery bez polskich znakow. Dlugosc tekstu sie nie zmienia."""
    text = (value or "").lower().replace("ł", "l")
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _words(value: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", fold(value)).split())


# ---------------------------------------------------------------- kolory

class _Color(NamedTuple):
    name: str
    codes: tuple[str, ...]  # skroty w indeksach dostawcy, np. TL-SZ-active-M-CZA
    other_names: tuple[str, ...] = ()


# Odmiana (czarny, czarne, czarna) dochodzi sama. Urwane slowa pochodza
# z tytulow Allegro ucinanych na 75 znakach.
_COLORS = (
    _Color("czarny", ("CZA",)),
    _Color("biały", ("BIA",)),
    _Color("czerwony", ("CZE",)),
    _Color("niebieski", ("NIE",)),
    _Color(
        "zielony", ("ZIE", "KHA"),
        ("khaki", "zielony-khaki", "zielony khaki", "zieleń", "stalowa zieleń"),
    ),
    _Color("żółty", ("ZOL", "ŻOL")),
    _Color(
        "różowy", ("ROZ",),
        ("róż", "różow", "stalowy różowy", "stalowa różowa", "stalowa róż", "stalowa róża"),
    ),
    _Color("brązowy", ("BRA",)),
    _Color("szary", ("SZA",)),
    _Color("turkusowy", ("TUR",)),
    _Color("fioletowy", ("FIO",), ("fiolet",)),
    _Color("srebrny", ("SRE",)),
    _Color("pomarańczowy", ("POM",), ("pomarańcz", "pomarańc")),
    _Color("granatowy", ("GRA",)),
    _Color("limonkowy", ("LIM",)),
    _Color("liliowy", ("LIL",)),
    _Color("bananowy", ("BAN",)),
    _Color("błękitny", ()),
)


def _inflections(color: _Color) -> tuple[str, ...]:
    stem = color.name[:-1]
    neuter = f"{stem}ie" if color.name.endswith("i") else f"{stem}e"
    return (color.name, neuter, f"{stem}a", *color.other_names)


_COLOR_BY_FORM = {fold(form): color.name for color in _COLORS for form in _inflections(color)}
_COLOR_BY_CODE = {code: color.name for color in _COLORS for code in color.codes}
_FORMS = sorted(_COLOR_BY_FORM, key=len, reverse=True)
_TRAILING_COLOR = re.compile(rf"(?:^|\s)({'|'.join(map(re.escape, _FORMS))})$")
_COLOR_SEPARATORS = re.compile(r"[\s/\-]+")


def color_of_word(word: str | None) -> str:
    """Kolor, od ktorego zaczyna sie slowo ("różowiutkie" -> "różowy")."""
    key = fold(word)
    return next((_COLOR_BY_FORM[form] for form in _FORMS if key.startswith(form)), "")


def normalize_color(value: str | None) -> str:
    """Kolor w rodzaju meskim. Nieznany lub dwukolorowy zostaje, jak byl."""
    text = " ".join((value or "").split())
    name = _COLOR_BY_FORM.get(fold(text), "")
    if not name and not re.search(r"[/\-]", text):
        found = {color_of_word(word) for word in text.split()} - {""}
        name = found.pop() if len(found) == 1 else ""
    return (name or text.lower()).capitalize()


def color_key(value: str | None) -> str:
    """Klucz do porownan: "Żółte" i "zolty" to ten sam kolor."""
    return fold(normalize_color(value))


def color_components(value: str | None) -> set[str]:
    """Klucze kolorow skladowych, np. "Czerwono-biały" zawiera bialy."""
    return {color_key(part) for part in _COLOR_SEPARATORS.split(value or "") if part}


def color_from_code(code: str | None) -> str:
    return _COLOR_BY_CODE.get((code or "").upper(), "")


def split_trailing_color(value: str | None) -> tuple[str, str]:
    """Oddziel kolor z konca nazwy. Kolor wraca w pisowni z faktury."""
    text = " ".join((value or "").split())
    match = _TRAILING_COLOR.search(fold(text))
    if not match:
        return text, ""
    return text[: match.start(1)].strip(" ,"), text[match.start(1):].lower()


def is_known_color(value: str | None) -> bool:
    return fold(value).strip() in _COLOR_BY_FORM


# ------------------------------------------------------- kategorie i serie

class _Category(NamedTuple):
    phrase: str
    name: str
    default_series: str | None
    priority: int


class _Series(NamedTuple):
    phrase: str
    name: str
    priority: int


# Wygrywa wyzszy priorytet, potem dluzsze haslo: "amortyzator do smyczy"
# to amortyzator, a "smycz z amortyzatorem" to smycz.
_CATEGORIES = (
    _Category("pas samochodowy", "Pas samochodowy", "Premium", 3),
    _Category("pas bezpieczenstwa", "Pas samochodowy", "Premium", 3),
    _Category("pas trekkingowy", "Pas trekkingowy", "Trek Go", 3),
    _Category("pas do biegania", "Pas trekkingowy", "Trek Go", 3),
    _Category("dogtrekking", "Pas trekkingowy", "Trek Go", 3),
    _Category("amortyzator do smyczy", "Amortyzator", "Premium", 3),
    _Category("amortyaator do smyczy", "Amortyzator", "Premium", 3),
    _Category("amortyzator", "Amortyzator", "Premium", 2),
    _Category("kamizelka ratunkowa", "Kapok", "Dive", 5),
    _Category("kamizelka", "Kamizelka", "Chłodząca", 3),
    _Category("kapok", "Kapok", None, 4),
    _Category("saszetki", "Saszetki", None, 2),
    _Category("saszetka", "Saszetki", None, 2),
    _Category("torebka", "Saszetki", None, 2),
    _Category("przysmaki", "Saszetki", None, 1),
    _Category("smycz automatyczna", "Smycz", "Handy", 2),
    # Linka Hexa jest w ofertach nazywana smycza treningowa.
    _Category("smycz treningowa", "Linka", None, 2),
    _Category("linka treningowa", "Linka", None, 2),
    _Category("obroza", "Obroża", None, 1),
    _Category("smycz", "Smycz", None, 1),
    _Category("szelki", "Szelki", None, 0),
)

# Slowa z faktur, ktore w tytule oferty moga byc zwyklym opisem.
_INVOICE_CATEGORIES = (
    _Category("sakwa", "Saszetki", None, 2),
    _Category("nerka", "Saszetki", None, 2),
    _Category("linka", "Linka", None, 2),
)

_SERIES = (
    # "Front Line (Premium) + seria" to ta druga seria.
    _Series("front line premium tropical", "Tropical", 5),
    _Series("front line tropical", "Tropical", 4),
    _Series("front line premium lumen", "Lumen", 5),
    _Series("front line lumen", "Lumen", 4),
    _Series("front line premium blossom", "Blossom", 5),
    _Series("front line blossom", "Blossom", 4),
    _Series("front line premium cordura", "Front Line Premium Cordura", 5),
    _Series("front line cordura", "Front Line Cordura", 4),
    _Series("front line premium", "Front Line Premium", 2),
    _Series("front line", "Front Line", 1),
    _Series("adventure soft", "Adventure Soft", 3),
    _Series("adventure dog", "Adventure Dog", 2),
    _Series("adventure", "Adventure", 1),
    _Series("safe hiking", "Safe Hiking", 2),
    _Series("lumen lite", "Lumen Lite", 2),
    _Series("lumen", "Lumen", 1),
    _Series("blossom", "Blossom", 2),
    _Series("tropical", "Tropical", 2),
    _Series("dive", "Dive", 3),
    _Series("active", "Active", 1),
    _Series("chlodzaca", "Chłodząca", 3),
    _Series("tradycyjna", "Active", 3),
    _Series("active pro", "Active Pro+", 4),
    _Series("na przysmaki", "Standard", 2),
    _Series("torebka na przysmaki", "Treat Basic", 3),
    _Series("trening sportowy", "Treat Basic", 2),
    _Series("outdoor", "Outdoor", 2),
    _Series("security", "Security", 2),
    _Series("tracker", "Tracker", 2),
    _Series("handy", "Handy", 2),
    _Series("automatyczna", "Handy", 1),
    _Series("dogi", "Dogi", 2),
    _Series("trek go", "Trek Go", 2),
    _Series("premium", "Premium", 0),
    _Series("trail bag", "Trail Bag", 2),
    _Series("standard", "Standard", 2),
    _Series("treat basic", "Treat Basic", 3),
    _Series("v2", "V2", 2),
    _Series("v1", "V1", 2),
)

# Skroty z indeksow dostawcy i serie spoza oferty sklepu.
_INVOICE_SERIES = (
    _Series("frolin prem", "Front Line Premium", 2),
    _Series("frolin cor", "Front Line Cordura", 4),
    _Series("frolin", "Front Line", 1),
    _Series("tropic", "Tropical", 2),
    _Series("tropi", "Tropical", 2),
    _Series("advsoft", "Adventure Soft", 3),
    _Series("advent", "Adventure", 1),
    _Series("outdoo", "Outdoor", 2),
    _Series("securi", "Security", 2),
    _Series("chl", "Chłodząca", 3),
    _Series("hexa 13mm 5m", "Treningowa wodoodporna 13mm 5m", 2),
    _Series("amor", "Amor", 1),
    _Series("classic", "Classic", 1),
    _Series("neon", "Neon", 1),
    _Series("reflective", "Reflective", 1),
    _Series("comfort", "Comfort", 1),
    _Series("sport", "Sport", 1),
)


def _best(rows, text: str):
    padded = f" {_words(text)} "
    found = [row for row in rows if f" {row.phrase} " in padded]
    return max(found, key=lambda row: (row.priority, len(row.phrase)), default=None)


def detect_offer(title: str | None) -> tuple[str, str]:
    """Kategoria i seria z tytulu oferty. Puste, gdy nie ma znanej kategorii."""
    category = _best(_CATEGORIES, title)
    if category is None:
        return "", ""
    series = _best(_SERIES, title)
    return category.name, series.name if series else category.default_series or ""


def detect_category(name: str | None) -> str:
    """Kategoria z nazwy produktu lub pozycji faktury."""
    found = _best(_CATEGORIES + _INVOICE_CATEGORIES, name)
    return found.name if found else ""


def detect_series(name: str | None) -> str:
    """Seria z nazwy produktu, pozycji faktury albo indeksu dostawcy."""
    # Literowki z faktur: "FrontLine", "Fron Line".
    text = re.sub(r"\bfront? ?line\b", "front line", _words(name))
    found = _best(_SERIES + _INVOICE_SERIES, text)
    if found:
        return found.name
    category = _best(_CATEGORIES + _INVOICE_CATEGORIES, name)
    return (category.default_series or "") if category else ""


def category_key(category: str | None) -> str:
    """Klucz do porownan kategorii; pas bezpieczenstwa to pas samochodowy."""
    key = fold(category).strip()
    return "pas samochodowy" if key == "pas bezpieczenstwa" else key


def series_key(series: str | None) -> str:
    """Klucz do porownan serii. Obie Cordury to jeden model w roznych kolorach."""
    key = fold(series).strip()
    return "front line cordura" if key == "front line premium cordura" else key


CATEGORY_KEYS = frozenset(
    category_key(row.name) for row in _CATEGORIES + _INVOICE_CATEGORIES
)


__all__ = [
    "CATEGORY_KEYS",
    "category_key",
    "color_components",
    "color_from_code",
    "color_key",
    "color_of_word",
    "detect_category",
    "detect_offer",
    "detect_series",
    "fold",
    "is_known_color",
    "normalize_color",
    "series_key",
    "split_trailing_color",
]
