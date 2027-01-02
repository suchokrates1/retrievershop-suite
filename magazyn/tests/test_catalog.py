"""Katalog slow: kolory, kategorie i serie z ofert, faktur i kodow dostawcy."""

from __future__ import annotations

import pytest

from magazyn.db import get_session
from magazyn.domain.catalog import (
    category_key,
    color_components,
    color_from_code,
    color_key,
    detect_category,
    detect_offer,
    detect_series,
    normalize_color,
    series_key,
    split_trailing_color,
)
from magazyn.domain.invoice_import import (
    _parse_tiptop_entry,
    import_invoice_rows,
    parse_product_name_to_fields,
)
from magazyn.models.products import Product, ProductSize


@pytest.mark.parametrize(
    "value, expected",
    [
        ("czarne", "Czarny"), ("ŻÓŁTA", "Żółty"), ("zolty", "Żółty"), ("niebieska", "Niebieski"),
        ("stalowa róż", "Różowy"), ("zielony-khaki", "Zielony"), ("czarny mat", "Czarny"),
        ("Czerwono-biały", "Czerwono-biały"), ("czarny pomarańczowy", "Czarny pomarańczowy"),
        ("złoty", "Złoty"), ("", ""), (None, ""),
    ],
)
def test_kolor_w_jednej_formie(value, expected):
    assert normalize_color(value) == expected


def test_klucze_kolorow():
    assert color_key("Żółte") == color_key("zolty")
    assert color_components("czarny/Pomarańczowe") == {"czarny", "pomaranczowy"}
    assert color_from_code("cza") == "czarny"
    assert color_from_code("XXX") == color_from_code(None) == ""


def test_kolor_z_konca_nazwy():
    assert split_trailing_color("Szelki Truelove  Active stalowa róż") == (
        "Szelki Truelove Active", "stalowa róż"
    )
    assert split_trailing_color("Szelki czarne Active") == ("Szelki czarne Active", "")


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Amortyzator do smyczy dla psa", ("Amortyzator", "Premium")),
        ("Smycz z amortyzatorem Truelove Adventure", ("Smycz", "Adventure")),
        ("Kamizelka ratunkowa dla psa", ("Kapok", "Dive")),
        ("Pas bezpieczeństwa dla psa", ("Pas samochodowy", "Premium")),
        ("Szelki Front Line Premium Tropical", ("Szelki", "Tropical")),
        ("Miska dla psa", ("", "")),
    ],
)
def test_kategoria_i_seria_z_oferty(title, expected):
    assert detect_offer(title) == expected


def test_kategoria_i_seria_z_faktury():
    assert detect_category("Nerka na smakołyki") == "Saszetki"
    assert detect_series("Szelki FrontLine Premium") == "Front Line Premium"
    assert detect_series("frolin-prem") == "Front Line Premium"
    assert detect_series("Smycz z amortyzatorem") == ""
    assert parse_product_name_to_fields("Miska dla psa") == (None, "Truelove", None)


def test_klucze_kategorii_i_serii():
    assert category_key("Pas bezpieczeństwa") == category_key("Pas samochodowy")
    assert series_key("Front Line Premium Cordura") == series_key("front line cordura")
    assert series_key("Front Line") != series_key("Front Line Premium")


@pytest.mark.parametrize(
    "variant, size, color",
    [
        ("Wariant: XL, czarny", "XL", "czarny"),
        ("Wariant: żółty, XXL", "2XL", "żółty"),
        ("Wariant: XXXL (60-65 cm)", "3XL", "turkusowy"),
        ("Wariant: żółty", "L", "żółty"),
        ("", "", "turkusowy"),
    ],
)
def test_pozycja_tiptop(variant, size, color):
    row = _parse_tiptop_entry(
        "1Szelki dla psa Truelove Tropical turkusowe (TL-SZ-tropic-L-TUR) "
        f"2,000 szt. 149,25 12 131,34 23% 213,56 {variant}\n"
        "Kod kreskowy: 5903751102223\nKod kreskowy: 6971818794686"
    )
    assert (row["Rozmiar"], row["Kolor"]) == (size, color)
    assert (row["Ilość"], row["Cena"]) == (2, 131.34)
    assert row["Barcode"] == "6971818794686"


def test_pozycja_tiptop_bez_ilosci_jest_pomijana():
    assert _parse_tiptop_entry("1Szelki dla psa Truelove") is None


def test_faktura_trafia_w_produkt_zapisany_inna_odmiana(app):
    with get_session() as db:
        product = Product(
            category="Pas samochodowy", brand="Truelove", series="Premium", color="Różowy"
        )
        product.sizes = [ProductSize(size="Uniwersalny", quantity=1)]
        db.add(product)
    import_invoice_rows(
        [{
            "Nazwa": "Pas bezpieczeństwa dla psa Truelove Premium", "Kolor": "różowe",
            "Rozmiar": "Uniwersalny", "Ilość": 2, "Cena": 53.33, "Barcode": None,
        }],
        "F/1", "TIP-TOP", "2026-12-01",
    )
    with get_session() as db:
        assert db.query(Product).count() == 1
        assert db.query(ProductSize).one().quantity == 3
