"""Towar sprzedany, zanim wpisano fakture: dostawa odejmuje go sama."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from magazyn.db import consume_stock, get_session, record_purchase
from magazyn.domain.inventory import update_quantity
from magazyn.domain.invoice_import import import_invoice_rows
from magazyn.models.products import Product, ProductSize, Sale
from magazyn.models.stocktakes import Stocktake, StocktakeItem
from magazyn.services import stocktake as stocktake_service
from magazyn.services.stock_adjust import adjust_stock

EAN = "6971818794709"


@pytest.fixture
def item(app):
    with app.app_context():
        with get_session() as db:
            product = Product(
                category="Szelki", brand="Truelove", series="Front Line Premium", color="Czarny"
            )
            db.add(product)
            db.flush()
            db.add(ProductSize(product_id=product.id, size="XL", quantity=0, barcode=EAN))
            product_id = product.id
        yield product_id


def _state(product_id):
    with get_session() as db:
        ps = db.query(ProductSize).filter_by(product_id=product_id, size="XL").one()
        short = sum(s.quantity_short for s in db.query(Sale).filter_by(product_id=product_id))
        return ps.quantity, Decimal(str(ps.stock_value or 0)), short


def test_delivery_takes_out_units_already_sold(item):
    consume_stock(item, "XL", 1, sale_price=195)
    assert _state(item) == (0, 0, 1)
    assert record_purchase(item, "XL", 5, 100) == 1
    assert _state(item) == (4, 400, 0)
    # Kolejna dostawa nie odejmuje drugi raz.
    assert record_purchase(item, "XL", 2, 100) == 0
    assert _state(item) == (6, 600, 0)


def test_partly_covered_sale_and_small_delivery(item):
    record_purchase(item, "XL", 1, 100)
    consume_stock(item, "XL", 4)
    assert _state(item) == (0, 0, 3)
    assert record_purchase(item, "XL", 2, 100) == 2
    assert _state(item) == (0, 0, 1)


def test_invoice_import_reports_what_it_took(item):
    consume_stock(item, "XL", 1)
    rows = [{
        "Nazwa": "Szelki", "Kolor": "Czarny", "Rozmiar": "XL",
        "Ilość": 3, "Cena": "100", "Barcode": EAN,
    }]
    settled = import_invoice_rows(rows, invoice_number="F1", delivery_date="2027-01-02")
    assert list(settled.values()) == [1]
    assert _state(item) == (2, 200, 0)
    assert import_invoice_rows(rows, invoice_number="F1", delivery_date="2027-01-02") == {}
    assert _state(item) == (2, 200, 0)


def test_manual_count_closes_the_shortage(item):
    consume_stock(item, "XL", 1)
    adjust_stock(item, "XL", set_to=4, unit_price=100)
    assert _state(item) == (4, 400, 0)


def test_manual_minus_one_is_not_taken_twice(item):
    consume_stock(item, "XL", 2)
    with get_session() as db:
        db.query(ProductSize).filter_by(product_id=item).one().quantity = 3
    update_quantity(item, "XL", "decrease")
    assert _state(item)[0] == 2
    assert _state(item)[2] == 1


def test_surplus_sold_after_scan_is_not_added_back(item):
    """Policzono 2 przy stanie 0, jedna sprzedano: zostaje 1, a nie 2."""
    with get_session() as db:
        size = db.query(ProductSize).filter_by(product_id=item).one()
        st = Stocktake(status="finished")
        db.add(st)
        db.flush()
        db.add(StocktakeItem(
            stocktake_id=st.id, product_size_id=size.id, expected_qty=0, scanned_qty=2,
            scanned_at=datetime.now() - timedelta(hours=1),
        ))
        st_id = st.id
    consume_stock(item, "XL", 1)
    with get_session() as db:
        st = db.get(Stocktake, st_id)
        stocktake_service.freeze_final(db, st)
        assert st.items[0].final_qty == 1
        stocktake_service.apply_results(db, st, [])
    assert _state(item)[0] == 1
    assert _state(item)[2] == 0


def test_delivery_form_and_invoice_tell_the_user(client, login, item):
    consume_stock(item, "XL", 1)
    page = client.post(
        "/deliveries",
        data={"ean": EAN, "product_id": "", "size": "", "quantity": "2", "price": "100"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Od dostawy odjęto 1 szt." in page

    consume_stock(item, "XL", 2)
    with get_session() as db:
        size_id = db.query(ProductSize).filter_by(product_id=item).one().id
    with client.session_transaction() as sess:
        sess["invoice_rows"] = [{"Ilość": 3, "Cena": "100", "Barcode": EAN}]
        sess["invoice_number"] = "F2"
    page = client.post(
        "/confirm_invoice",
        data={"accept_0": "1", "ps_id_0": str(size_id)},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "sprzedane przed jej wpisaniem" in page
    assert _state(item)[0] == 2


def _sell_for_order(product_id, order_id, quantity=1):
    from magazyn.models.orders import Order

    with get_session() as db:
        db.add(Order(order_id=order_id, platform="allegro"))
    consume_stock(product_id, "XL", quantity, order_id=order_id)


def test_return_before_delivery_only_cancels_the_shortage(item):
    from magazyn.services.return_stock import _restore_stock_for_return_item

    _sell_for_order(item, "o1")
    with get_session() as db:
        ps = db.query(ProductSize).filter_by(product_id=item).one()
        assert _restore_stock_for_return_item(db, "o1", ps, 1) == 1
    assert _state(item) == (0, 0, 0)
    assert record_purchase(item, "XL", 5, 100) == 0
    assert _state(item) == (5, 500, 0)


def test_return_after_delivery_goes_back_to_stock(item):
    from magazyn.services.return_stock import _restore_stock_for_return_item

    _sell_for_order(item, "o2")
    record_purchase(item, "XL", 5, 100)
    with get_session() as db:
        ps = db.query(ProductSize).filter_by(product_id=item).one()
        _restore_stock_for_return_item(db, "o2", ps, 1)
    assert _state(item)[0] == 5


def test_withdrawn_sale_gives_back_only_what_left_the_stock(item):
    from magazyn.services.print_sale_correction import _restore_sale

    record_purchase(item, "XL", 1, 100)
    _sell_for_order(item, "o3", 3)
    with get_session() as db:
        _restore_sale(db, db.query(Sale).filter_by(product_id=item).one(), [])
    quantity, _value, short = _state(item)
    assert (quantity, short) == (1, 0)
