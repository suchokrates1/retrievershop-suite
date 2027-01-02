import json
from decimal import Decimal

import pytest

from magazyn.constants import ALL_SIZES, SIZED_SIZES, UNIWERSALNY
from magazyn.domain.products import (
    _to_int,
    create_product,
    get_product_details,
    SIZING_MODE_SIZED,
    SIZING_MODE_UNIVERSAL,
)
from magazyn.models.printing import PrintedOrder
from magazyn.models.products import Product, ProductSize, PurchaseBatch
from magazyn.services.product_detail import build_product_detail_context, build_product_history_payload
from magazyn.tests.conftest import make_product


def test_add_and_edit_item(app_mod, client, login):
    data_add = {
        "sizing_mode": "sized",
        "category": "Szelki",
        "brand": "Truelove",
        "series": "Front Line",
        "color": "Czerwony",
        "quantity_M": "2",
        "barcode_M": "11100000",
    }
    resp = client.post("/add_item", data=data_add)
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        prod = db.query(Product).filter_by(category="Szelki", series="Front Line").first()
        assert prod is not None
        prod_id = prod.id
        ps = (
            db.query(ProductSize)
            .filter_by(product_id=prod_id, size="M")
            .first()
        )
        assert ps.quantity == 2
        assert ps.barcode == "11100000"

    data_edit = {
        "sizing_mode": "sized",
        "category": "Szelki",
        "brand": "Truelove",
        "series": "Front Line Premium",
        "color": "Zielony",
        "quantity_M": "5",
        "barcode_M": "11100000",
    }
    resp = client.post(f"/edit_item/{prod_id}", data=data_edit)
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        prod = db.get(Product, prod_id)
        assert prod.series == "Front Line Premium"
        assert prod.color == "Zielony"
        ps = (
            db.query(ProductSize)
            .filter_by(product_id=prod_id, size="M")
            .first()
        )
        assert ps.quantity == 5


def test_barcode_scan(app_mod, client, login):
    with app_mod.get_session() as db:
        prod = make_product(series="Front Line", color="Zielony")
        db.add(prod)
        db.flush()
        ps = ProductSize(
            product_id=prod.id, size="M", quantity=1, barcode="111"
        )
        db.add(ps)
        db.flush()
        ps_id = ps.id

    resp = client.post("/barcode_scan", json={"barcode": "111"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "Front Line" in data["name"]
    assert data["color"] == "Zielony"
    assert data["size"] == "M"
    assert data["product_size_id"] == ps_id


def test_barcode_scan_invalid(app_mod, client, login):
    resp = client.post("/barcode_scan", json={"barcode": "999"})
    assert resp.status_code == 404
    assert "Nie znaleziono" in resp.get_json()["error"]
    with client.session_transaction() as sess:
        assert not sess.get("_flashes")


def test_barcode_scan_empty(app_mod, client, login):
    resp = client.post("/barcode_scan", json={"barcode": ""})
    assert resp.status_code == 400


def test_label_scan_by_order_id(app_mod, client, login):
    order_payload = {
        "order_id": "ORD-1",
        "products": [{"name": "Prod X", "quantity": 2, "attributes": []}],
        "package_ids": ["PKG-1"],
    }
    with app_mod.get_session() as db:
        db.add(
            PrintedOrder(
                order_id="ORD-1",
                printed_at="2025-01-01T00:00:00",
                last_order_data=json.dumps(order_payload),
            )
        )

    resp = client.post("/label_scan", json={"barcode": "ORD-1"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["order_id"] == "ORD-1"
    assert data["products"]
    assert data["products"][0]["name"] == "Prod X"
    assert data["products"][0]["quantity"] == 2


def test_label_scan_by_package_id(app_mod, client, login):
    order_payload = {
        "order_id": "ORD-2",
        "products": [{"name": "Prod Y", "quantity": 1, "attributes": []}],
        "package_ids": ["PKG-XYZ"],
    }
    with app_mod.get_session() as db:
        db.add(
            PrintedOrder(
                order_id="ORD-2",
                printed_at="2025-01-01T00:00:00",
                last_order_data=json.dumps(order_payload),
            )
        )

    resp = client.post("/label_scan", json={"barcode": "PKG-XYZ"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["order_id"] == "ORD-2"
    assert data["products"][0]["name"] == "Prod Y"


def test_label_scan_not_found(app_mod, client, login):
    resp = client.post("/label_scan", json={"barcode": "NOPE"})
    assert resp.status_code == 404


def test_delete_item(app_mod, client, login):
    with app_mod.get_session() as db:
        prod = make_product(series="Front Line", color="Green")
        db.add(prod)
        db.flush()
        db.add(ProductSize(product_id=prod.id, size="M", quantity=2))
        prod_id = prod.id

    resp = client.post(f"/delete_item/{prod_id}")
    assert resp.status_code == 302
    with app_mod.get_session() as db:
        assert db.get(Product, prod_id) is None
        assert not db.query(ProductSize).filter_by(product_id=prod_id).first()


def test_items_forms_include_csrf_token(app_mod, client, login):

    with app_mod.get_session() as db:
        prod = make_product(color="Czarny")
        db.add(prod)
        db.flush()
        db.add(ProductSize(product_id=prod.id, size="M", quantity=1))

    resp = client.get("/items")
    html = resp.get_data(as_text=True)
    from flask import session as flask_session

    with client.session_transaction() as sess:
        with app_mod.app.test_request_context():
            for k, v in sess.items():
                flask_session[k] = v
            token = app_mod.app.jinja_env.globals["csrf_token"]()
    assert html.count(token) >= 3


def test_edit_item_get_shows_product_details(app_mod, client, login):

    with app_mod.get_session() as db:
        prod = make_product(series="Front Line", color="Blue")
        db.add(prod)
        db.flush()
        db.add(
            ProductSize(
                product_id=prod.id, size="M", quantity=4, barcode="123"
            )
        )
        pid = prod.id

    resp = client.get(f"/edit_item/{pid}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Front Line" in html
    assert "Blue" in html


def test_product_detail_service_builds_stock_and_delivery_context(app_mod):
    with app_mod.get_session() as db:
        product = make_product(series="Front Line", color="Blue")
        db.add(product)
        db.flush()
        db.add(ProductSize(product_id=product.id, size="M", quantity=4, barcode="123"))
        db.add(
            PurchaseBatch(
                product_id=product.id,
                size="M",
                quantity=3,
                price=Decimal("10.50"),
                purchase_date="2026-04-27",
                barcode="123",
                invoice_number="FV/1",
                supplier="TipTop",
            )
        )
        product_id = product.id

    context = build_product_detail_context(product_id)

    assert context is not None
    assert context["total_in_stock"] == 4
    assert context["total_delivered"] == 3
    assert context["sizes"][0]["purchase_price"] == Decimal("10.50")


def test_product_history_service_returns_delivery_payload(app_mod):
    with app_mod.get_session() as db:
        product = make_product(series="Front Line", color="Blue")
        db.add(product)
        db.flush()
        db.add(
            PurchaseBatch(
                product_id=product.id,
                size="M",
                quantity=2,
                price=Decimal("12.00"),
                purchase_date="2026-04-27",
                invoice_number="FV/2",
                supplier="TipTop",
            )
        )
        product_id = product.id

    payload, status_code = build_product_history_payload(
        product_id,
        history_type="deliveries",
    )

    assert status_code == 200
    assert payload["total"] == 1
    assert payload["items"][0]["price"] == 12.0


def test_product_history_service_returns_404_for_missing_product(app_mod):
    payload, status_code = build_product_history_payload(999999)

    assert status_code == 404
    assert payload == {"error": "not_found"}


def test_items_page_displays_barcodes(app_mod, client, login):

    with app_mod.get_session() as db:
        prod = make_product(color="Czarny")
        db.add(prod)
        db.flush()
        db.add(
            ProductSize(
                product_id=prod.id, size="M", quantity=2, barcode="321"
            )
        )

    resp = client.get("/items")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "321" not in html


def test_scan_barcode_page_contains_csrf(app_mod, client, login):

    resp = client.get("/scan_barcode")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    from flask import session as flask_session

    with client.session_transaction() as sess:
        with app_mod.app.test_request_context():
            for k, v in sess.items():
                flask_session[k] = v
            token = app_mod.app.jinja_env.globals["csrf_token"]()
    assert token in html


def test_edit_nonexistent_product_returns_404(app_mod, client, login):
    resp = client.get("/edit_item/999")
    assert resp.status_code == 404


def test_delete_nonexistent_product_returns_404(app_mod, client, login):
    resp = client.post("/delete_item/999")
    assert resp.status_code == 404


def test_add_item_rejects_negative_quantity(app_mod, client, login):

    data = {
        "name": "NegProd",
        "color": "Czerwony",
        "quantity_M": "-1",
    }
    resp = client.post("/add_item", data=data)
    # Form should re-render when validation fails
    assert resp.status_code == 200

    with app_mod.get_session() as db:
        assert db.query(Product).filter(Product._name == "NegProd").first() is None


def test_add_item_does_not_create_phantom_sizes(app_mod, client, login):
    """create_product nie powinien tworzyc pustych wierszy ProductSize dla
    rozmiarow, ktorych formularz nie wypelnil (ani ilosc, ani kod)."""
    data_add = {
        "category": "Szelki",
        "brand": "Truelove",
        "series": "Front Line",
        "color": "Bordowy",
        "quantity_M": "2",
        "barcode_M": "11100001",
    }
    resp = client.post("/add_item", data=data_add)
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        prod = db.query(Product).filter_by(category="Szelki", color="Bordowy").first()
        assert prod is not None
        sizes = db.query(ProductSize).filter_by(product_id=prod.id).all()
        assert {s.size for s in sizes} == {"M"}


def test_edit_item_does_not_create_phantom_sizes(app_mod, client, login):
    """update_product nie powinien tworzyc pustego wiersza dla rozmiaru bez
    ilosci i bez kodu kreskowego przy edycji istniejacego produktu."""
    data_add = {
        "category": "Szelki",
        "brand": "Truelove",
        "series": "Front Line",
        "color": "Turkusowy",
        "quantity_M": "2",
        "barcode_M": "11100002",
    }
    resp = client.post("/add_item", data=data_add)
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        prod_id = (
            db.query(Product).filter_by(category="Szelki", color="Turkusowy").first().id
        )

    data_edit = {
        "category": "Szelki",
        "brand": "Truelove",
        "series": "Front Line",
        "color": "Turkusowy",
        "quantity_M": "5",
        "barcode_M": "11100002",
        "quantity_L": "0",
    }
    resp = client.post(f"/edit_item/{prod_id}", data=data_edit)
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        sizes = db.query(ProductSize).filter_by(product_id=prod_id).all()
        assert {s.size for s in sizes} == {"M"}


def test_add_item_rejects_mixed_uniwersalny_and_sized(app_mod, client, login):
    data_add = {
        "category": "Szelki",
        "brand": "Truelove",
        "series": "Front Line",
        "color": "Kremowy",
        "quantity_M": "2",
        "quantity_Uniwersalny": "3",
    }
    resp = client.post("/add_item", data=data_add)
    assert resp.status_code == 302
    with app_mod.get_session() as db:
        assert db.query(Product).filter_by(color="Kremowy").first() is None


def test_domain_create_product_persists_sizes(app_mod):
    quantities = {size: idx for idx, size in enumerate(SIZED_SIZES, start=1)}
    barcodes = {size: f"{10000000 + idx:08d}" for idx, size in enumerate(SIZED_SIZES, start=1)}

    product = create_product(
        category="Szelki",
        brand="Truelove",
        series="Front Line",
        color="Niebieski",
        quantities=quantities,
        barcodes=barcodes,
        sizing_mode=SIZING_MODE_SIZED,
    )

    assert product.id is not None

    details, sizes = get_product_details(product.id)
    assert details["id"] == product.id
    assert details["category"] == "Szelki"
    assert details["brand"] == "Truelove"
    assert details["series"] == "Front Line"
    assert details["color"] == "Niebieski"
    for size in SIZED_SIZES:
        assert sizes[size]["quantity"] == quantities[size]
        assert sizes[size]["barcode"] == barcodes[size]


def test_domain_rejects_mixed_sizing_including_barcodes(app_mod):
    with pytest.raises(ValueError, match="nie może mieć danych"):
        create_product(
            category="Szelki",
            brand="Truelove",
            series="Front Line",
            color="Czarny",
            quantities={"M": 1, UNIWERSALNY: 0},
            barcodes={"M": None, UNIWERSALNY: "5901234123457"},
            sizing_mode=SIZING_MODE_SIZED,
        )


def test_domain_creates_universal_product_with_one_size_row(app_mod):
    product = create_product(
        category="Pas bezpieczeństwa",
        brand="Truelove",
        series=None,
        color="Czarny",
        quantities={UNIWERSALNY: 2},
        barcodes={UNIWERSALNY: "5901234123457"},
        sizing_mode=SIZING_MODE_UNIVERSAL,
    )
    with app_mod.get_session() as db:
        sizes = db.query(ProductSize).filter_by(product_id=product.id).all()
        assert {size.size for size in sizes} == {UNIWERSALNY}


def test_to_int_handles_strings_with_spaces():
    assert _to_int("1 234") == 1234
    assert _to_int("12,5") == 125
    assert _to_int(None) == 0
