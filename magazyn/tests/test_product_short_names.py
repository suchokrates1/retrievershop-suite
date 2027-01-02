"""Skrocone nazwy: caly katalog sklepu, kolory i miejsca, ktore je pokazuja."""

import json

import pytest

from magazyn.db import get_session
from magazyn.domain.dashboard import DashboardService
from magazyn.domain.product_short_names import inflect_color, short_product_name
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.models.printing import PrintedOrder
from magazyn.models.products import Product, ProductSize
from magazyn.settings_store import settings_store

# (kategoria, seria, kolory w bazie) - stan katalogu z 2026-12-27
CATALOG = {
    ("Amortyzator", "Premium"): ("Czarny", "Czerwony", "Pomarańczowy", "Żółty"),
    ("Kamizelka", "Chłodząca"): ("liliowy", "pomarańczowa", "żółta"),
    ("Kapok", "Dive"): ("bananowy", "liliowy", "pomarańczowy"),
    ("Linka", None): ("czerwona", "pomarańczowa"),
    ("Obroża", "Active"): ("czarny", "czerwony", "limonkowy"),
    ("Obroża", "Dogi"): ("czarny",),
    ("Obroża", "Lumen"): ("czarny", "żółty"),
    ("Obroża", "Tropical"): ("turkusowa",),
    ("Pas samochodowy", "Premium"): ("Czarny", "Różowy", "Srebrny", "zielony"),
    ("Pas trekkingowy", "Trek Go"): ("Czarny", "Limonkowy", "Pomarańczowy"),
    ("Saszetki", "Standard"): ("limonkowy", "pomarańczowy"),
    ("Saszetki", "Trail Bag"): ("czarna",),
    ("Saszetki", "Treat Basic"): ("różowa", "zielona"),
    ("Saszetki", "V1"): ("czarna",),
    ("Saszetki", "V2"): ("czarna",),
    ("Smycz", "Active"): ("Granatowy",),
    ("Smycz", "Active Pro+"): ("bananowa", "liliowa"),
    ("Smycz", "Adventure"): ("czarny",),
    ("Smycz", "Dogi"): ("pomarańczowy",),
    ("Smycz", "Handy"): ("czarna", "czerwona", "pomarańczowa", "różowa"),
    ("Szelki", "Active"): ("Czarny",),
    ("Szelki", "Adventure Dog"): ("Błękitny", "Czarny"),
    ("Szelki", "Adventure Soft"): ("czarny", "fiolet", "zielony"),
    ("Szelki", "Blossom"): ("Czerwony", "Granatowy"),
    ("Szelki", "Front Line"): ("Brązowe", "Czarny", "Czerwony", "Limonkowy", "Pomarańczowe"),
    ("Szelki", "Front Line Cordura"): ("bananowe", "liliowe"),
    ("Szelki", "Front Line Premium"): (
        "Brązowy", "Czarny", "Czerwony", "Fioletowy", "Granatowy",
        "Niebieski", "Pomarańczowy", "Różowy", "Szary", "Zielony",
    ),
    ("Szelki", "Front Line Premium Cordura"): ("Czarny", "Pomarańczowy"),
    ("Szelki", "Lumen"): ("Czarny", "Pomarańczowe", "Żółte"),
    ("Szelki", "Lumen Lite"): ("Pomarańczowy", "Żółty"),
    ("Szelki", "Outdoor"): ("Czerwony", "czarny", "pomarańczowy"),
    ("Szelki", "Safe Hiking"): ("Czarny", "Czerwony"),
    ("Szelki", "Security"): ("Czarny", "Pomarańczowe"),
    ("Szelki", "Tracker"): ("Czarny", "Pomarańczowe"),
    ("Szelki", "Tropical"): ("Turkusowy", "fioletowe"),
}


def test_kazdy_produkt_ma_inny_skrot():
    names = [
        short_product_name(category, series, color)
        for (category, series), colors in CATALOG.items()
        for color in colors
    ]
    assert len(names) == 85
    assert len(set(names)) == len(names)


@pytest.mark.parametrize(
    ("category", "series", "color", "size", "expected"),
    [
        ("Szelki", "Front Line Premium", "Czerwony", "S", "Szelki Premium S czerwone"),
        ("Szelki", "Front Line Premium", "Niebieski", "2XL", "Szelki Premium 2XL niebieskie"),
        ("Szelki", "Front Line Premium Cordura", "Czarny", "M", "Szelki Premium Cordura M czarne"),
        ("Szelki", "Front Line Cordura", "liliowe", "M", "Szelki Cordura M liliowe"),
        ("Szelki", "Front Line", "Czarny", "L", "Szelki Front Line L czarne"),
        ("Szelki", "Adventure Soft", "fiolet", "L", "Szelki Adventure Soft L fioletowe"),
        ("Pas samochodowy", "Premium", "Czarny", "Uniwersalny", "Pas czarny"),
        ("Pas trekkingowy", "Trek Go", "Czarny", "Uniwersalny", "Pas Trek Go czarny"),
        ("Smycz", "Active", "Granatowy", "M", "Smycz Active M granatowa"),
        ("Smycz", "Active Pro+", "bananowa", "L", "Smycz Active Pro L bananowa"),
        ("Obroża", "Tropical", "turkusowa", "XS", "Obroża Tropical XS turkusowa"),
        ("Kamizelka", "Chłodząca", "liliowy", "M", "Kamizelka M liliowa"),
        ("Kapok", "Dive", "bananowy", "S", "Kapok S bananowy"),
        ("Saszetki", "Trail Bag", "czarna", "Uniwersalny", "Saszetka Trail Bag czarna"),
        ("Linka", None, "czerwona", "Uniwersalny", "Linka czerwona"),
        ("Amortyzator", "Premium", "Żółty", "Uniwersalny", "Amortyzator żółty"),
        ("Miska", "Nowa", "Czarna", "M", "Miska Nowa M czarna"),
        (None, None, None, None, "Produkt"),
    ],
)
def test_skrot_produktu(category, series, color, size, expected):
    assert short_product_name(category, series, color, size) == expected


@pytest.mark.parametrize(
    ("color", "gender", "expected"),
    [
        ("Niebieski", "f", "niebieska"),
        ("niebieskie", "m", "niebieski"),
        ("Szary", "pl", "szare"),
        ("khaki", "pl", "khaki"),
        ("zielony-khaki", "pl", "zielony-khaki"),
        ("", "f", ""),
    ],
)
def test_kolor_w_rodzaju(color, gender, expected):
    assert inflect_color(color, gender) == expected


@pytest.fixture
def paczka(app):
    with get_session() as db:
        belt = Product(category="Pas samochodowy", series="Premium", color="Czarny")
        belt.sizes = [ProductSize(size="Uniwersalny", quantity=9, barcode="6900000000001")]
        db.add(belt)
        db.add(Order(order_id="ORD-S", platform="allegro", date_add=1, payment_done=10))
        db.flush()
        title = "Pas bezpieczeństwa Truelove Premium do auta czarny"
        db.add(OrderProduct(
            order_id="ORD-S", name=title, quantity=2, price_brutto=5,
            product_size_id=belt.sizes[0].id,
        ))
        db.add(PrintedOrder(
            order_id="ORD-S", printed_at="2026-12-27T10:00:00",
            last_order_data=json.dumps({"products": [{"name": title, "quantity": 2, "attributes": ""}]}),
        ))
    return title


def test_skan_produktu_i_paczki_podaje_skrot(client, login, paczka):
    product = client.post("/barcode_scan", json={"barcode": "6900000000001"}).get_json()
    assert product["short_name"] == "Pas czarny"
    label = client.post("/label_scan", json={"barcode": "ORD-S"}).get_json()
    assert [(p["short_name"], p["quantity"]) for p in label["products"]] == [("Pas czarny", 2)]


def test_strona_glowna_uzywa_skrotow(client, login, paczka):
    with get_session() as db:
        service = DashboardService(db, settings_store)
        assert service.get_bestsellers()[0]["short_name"] == "Pas czarny"
        assert [row["name"] for row in service.get_slow_movers()] == ["Pas czarny"]
        assert service.get_latest_orders()[0]["product_names"] == ["Pas czarny"]
        returns = [{"order_id": "ORD-S", "items": [{"name": paczka, "quantity": 1}]}]
        assert service._with_short_names(returns)[0]["items"][0]["name"] == "Pas czarny"
    assert client.get("/").status_code == 200


def test_spakowanie_jest_w_odpowiedzi_skanu(client, login, paczka):
    with get_session() as db:
        db.add(OrderStatusLog(order_id="ORD-S", status="wydrukowano"))
    assert client.post("/label_scan", json={"barcode": "ORD-S"}).get_json()["packing"] is None
    scans = [
        client.post("/barcode_scan", json={"barcode": "6900000000001"}).get_json()["packing"]
        for _ in range(2)
    ]
    assert scans == [{"done": 1, "total": 2}, {"done": 2, "total": 2}]


def test_bestsellery_maja_stala_liczbe_zapytan(app):
    from sqlalchemy import event

    def queries(variants: int) -> tuple[int, list[dict]]:
        with get_session() as db:
            for number in range(variants):
                product = Product(category="Szelki", series=f"Seria {variants}-{number}", color="Czarny")
                product.sizes = [ProductSize(size="M", quantity=1)]
                order_id = f"B-{variants}-{number}"
                db.add_all([product, Order(order_id=order_id, platform="allegro", date_add=1, payment_done=10)])
                db.flush()
                db.add(OrderProduct(
                    order_id=order_id, name="x", quantity=number + 1, price_brutto=5,
                    product_size_id=product.sizes[0].id,
                ))
                db.add(OrderStatusLog(order_id=order_id, status="wydrukowano"))
        count = 0

        def counted(*_args):
            nonlocal count
            count += 1

        with get_session() as db:
            engine = db.get_bind()
            event.listen(engine, "before_cursor_execute", counted)
            try:
                items = DashboardService(db, settings_store).get_bestsellers(limit=5)
            finally:
                event.remove(engine, "before_cursor_execute", counted)
        return count, items

    few, _ = queries(2)
    many, items = queries(12)
    assert few == many
    assert [item["quantity"] for item in items] == [12, 11, 10, 9, 8]
