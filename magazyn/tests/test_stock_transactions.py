"""Stan schodzi raz i w calosci, a sklep dostaje ilosc do sprzedania."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pandas as pd
import pytest

from magazyn.db import get_session
from magazyn.domain import inventory
from magazyn.domain.inventory import ensure_fulfilled_order_sale, import_from_dataframe
from magazyn.domain.products import update_product
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.models.products import Product, ProductSize, PurchaseBatch, Sale
from magazyn.services import order_status, woo_stock_reconcile
from magazyn.services.order_item_edit import edit_order_item_variant
from magazyn.services.return_stock import _restore_stock_for_return_item


def _sizes(**quantities):
    with get_session() as db:
        product = Product(category="Szelki", brand="Truelove", series="Blossom",
                          color="Czarny", woo_product_id=10)
        db.add(product)
        db.flush()
        ids = []
        for number, (name, quantity) in enumerate(quantities.items()):
            size = ProductSize(
                product_id=product.id, size=name, quantity=quantity, barcode=f"kod-{name}",
                stock_value=Decimal(10 * quantity), woo_variation_id=100 + number,
            )
            db.add(size)
            db.flush()
            ids.append(size.id)
        return ids


def _order(order_id, size_ids, status=None, quantity=1, price=100, **fields):
    with get_session() as db:
        db.add(Order(order_id=order_id, **fields))
        db.flush()
        for size_id in size_ids:
            db.add(OrderProduct(
                order_id=order_id, name="Szelki", quantity=quantity, price_brutto=price,
                product_size_id=size_id, match_source="manual",
            ))
        if status:
            db.add(OrderStatusLog(order_id=order_id, status=status))


def _stock(*size_ids):
    with get_session() as db:
        return [db.get(ProductSize, size_id).quantity for size_id in size_ids]


def _sales(order_id):
    with get_session() as db:
        return db.query(Sale).filter_by(order_id=order_id).order_by(Sale.id).all()


@pytest.fixture
def pushed(monkeypatch):
    """Stany wyslane do sklepu: wariant -> ostatnia ilosc."""
    sent = {}
    monkeypatch.setattr(woo_stock_reconcile, "WooClient", lambda: None)
    monkeypatch.setattr(
        woo_stock_reconcile, "_set_variation_stock",
        lambda _client, *, variation_id, quantity, **_kw: sent.__setitem__(variation_id, quantity),
    )
    return sent


def test_error_on_second_item_rolls_back_the_first(app, monkeypatch):
    with app.app_context():
        ids = _sizes(M=3, L=3)
        _order("o1", ids)
        real, calls, alerts = inventory.consume_stock, [], []

        def second_fails(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("baza padla")
            return real(*args, **kwargs)

        monkeypatch.setattr(inventory, "consume_stock", second_fails)
        monkeypatch.setattr(order_status, "send_critical_alert", lambda *a: alerts.append(a))
        with get_session() as db:
            order_status.add_order_status(db, "o1", "spakowano", send_email=False)
        assert _stock(*ids) == [3, 3] and _sales("o1") == []
        assert len(alerts) == 1

        with get_session() as db:
            order_status.add_order_status(db, "o1", "wyslano", send_email=False)
        assert _stock(*ids) == [2, 2] and len(_sales("o1")) == 2


def test_shop_gets_stock_without_units_waiting_for_packing(app, pushed):
    with app.app_context():
        size_id, = _sizes(M=1)
        _order("o2", [size_id], "pobrano")
        assert pushed == {100: 0}

        with get_session() as db:
            order_status.add_order_status(db, "o2", "spakowano", send_email=False)
        assert _stock(size_id) == [0] and pushed == {100: 0}


def test_cancel_and_return_update_the_shop(app, pushed):
    from magazyn.services.order_cancel import apply_external_status

    with app.app_context():
        size_id, = _sizes(M=2)
        _order("o3", [size_id], "pobrano")
        assert pushed == {100: 1}
        with get_session() as db:
            apply_external_status(db, "o3", "anulowano", notes="")
        assert pushed == {100: 2}

        _order("o4", [size_id], "spakowano")
        ensure_fulfilled_order_sale("o4")
        assert pushed == {100: 1}
        with get_session() as db:
            _restore_stock_for_return_item(db, "o4", db.get(ProductSize, size_id), 1)
        assert pushed == {100: 2}


def test_rolled_back_change_is_not_sent_to_the_shop(app, pushed):
    with app.app_context():
        size_id, = _sizes(M=2)
        pushed.clear()
        with pytest.raises(RuntimeError):
            with get_session() as db:
                db.get(ProductSize, size_id).quantity = 7
                db.flush()
                raise RuntimeError
        assert pushed == {}


def test_two_units_are_sold_for_the_price_of_two(app):
    with app.app_context():
        size_id, = _sizes(M=5)
        _order("allegro_q", [size_id], quantity=2)
        ensure_fulfilled_order_sale("allegro_q")
        sale, = _sales("allegro_q")
        assert (sale.sale_price, sale.purchase_cost) == (Decimal("200.00"), Decimal("20.00"))
        assert sale.commission_fee > 0


@pytest.mark.parametrize(
    "fields, expected",
    [({"payment_method": "card"}, ["2.50", "1.50"]), ({"payment_method_cod": True}, ["0.00", "0.00"])],
)
def test_shop_commission(app, fields, expected):
    with app.app_context():
        ids = _sizes(M=5, L=5)
        _order("woo_5", ids, **fields)
        ensure_fulfilled_order_sale("woo_5")
        assert [str(sale.commission_fee) for sale in _sales("woo_5")] == expected


def test_variant_swap_moves_sale_to_the_new_size(app, monkeypatch):
    with app.app_context():
        old, new = _sizes(M=5, L=5)
        _order("woo_6", [old], "spakowano", payment_method="card")
        ensure_fulfilled_order_sale("woo_6")
        with get_session() as db:
            item_id = db.query(OrderProduct.id).filter_by(order_id="woo_6").scalar()
        edit_order_item_variant("woo_6", item_id, new)
        assert _stock(old, new) == [5, 4]
        before, after = _sales("woo_6")
        assert (before.sale_price, before.commission_fee) == (0, 0)
        assert (str(after.sale_price), str(after.commission_fee)) == ("100.00", "2.50")


def test_edit_form_does_not_undo_sales(app):
    with app.app_context():
        size_id, = _sizes(M=5)
        with get_session() as db:
            product_id = db.get(ProductSize, size_id).product_id
        _order("o7", [size_id])
        ensure_fulfilled_order_sale("o7")  # sprzedaz po otwarciu formularza
        for typed, expected in ((5, 4), (7, 6)):
            update_product(
                product_id, "Szelki", "Truelove", "Blossom", "Czarny",
                {"M": typed}, {"M": None}, loaded_quantities={"M": 5},
            )
            assert _stock(size_id) == [expected]


def test_excel_import_keeps_value_and_rejects_wrong_file(app):
    with app.app_context():
        import_from_dataframe(pd.DataFrame([{"Nazwa": "X", "Kolor": "Y", "Ilość (M)": 0}]))
        with get_session() as db:
            size = db.query(ProductSize).one()
            size.quantity, size.stock_value, size_id = 4, Decimal("40"), size.id
        import_from_dataframe(pd.DataFrame([{"Nazwa": "X", "Kolor": "Y", "Ilość (M)": 2}]))
        with get_session() as db:
            assert db.get(ProductSize, size_id).stock_value == Decimal("20")
        for columns in ({"Nazwa": "X", "Kolor": "Y", "M": 9}, {"Nazwa": "X", "Ilość (M)": 9}):
            with pytest.raises(ValueError, match="brakuje kolumn"):
                import_from_dataframe(pd.DataFrame([columns]))
        assert _stock(size_id) == [2]


def test_identical_invoice_lines_count_but_repeated_import_does_not(app):
    from magazyn.domain.invoice_import import import_invoice_rows

    line = {"Nazwa": "Szelki Truelove Blossom", "Kolor": "Czarny", "Rozmiar": "M",
            "Ilość": 1, "Cena": 50, "Barcode": None}
    with app.app_context():
        for _ in range(2):
            import_invoice_rows([line, line], "FV/1", "TIP-TOP", "2026-07-01")
        with get_session() as db:
            assert db.query(PurchaseBatch).count() == 2
            assert db.query(ProductSize).one().quantity == 2


def _parallel(function, arguments):
    with ThreadPoolExecutor(len(arguments)) as pool:
        return list(pool.map(function, arguments))


def test_postgres_one_sale_when_two_processes_pack(postgres):
    ids = _sizes(M=10, L=10)
    _order("p1", ids)
    results = _parallel(ensure_fulfilled_order_sale, ["p1"] * 6)
    assert results.count(True) == 1
    assert _stock(*ids) == [9, 9] and len(_sales("p1")) == 2


def test_postgres_parallel_orders_and_returns_keep_the_count(postgres):
    first, second = _sizes(M=50, L=50)
    orders = [f"p{number}" for number in range(12)]
    for number, order_id in enumerate(orders):
        # Odwrotna kolejnosc pozycji: bez stalej kolejnosci blokad zakleszczenie.
        _order(order_id, [first, second] if number % 2 else [second, first])
    _parallel(ensure_fulfilled_order_sale, orders)
    assert _stock(first, second) == [38, 38]

    def give_back(order_id):
        with get_session() as db:
            _restore_stock_for_return_item(db, order_id, db.get(ProductSize, first), 1)

    _parallel(give_back, orders[:6] * 2)
    assert _stock(first, second) == [44, 38]
    with get_session() as db:
        assert db.get(ProductSize, first).stock_value == Decimal("440.00")
