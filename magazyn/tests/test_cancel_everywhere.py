"""Anulowanie ma jeden skutek bez wzgledu na to, skad przyszlo."""

from decimal import Decimal

import pytest

from magazyn.db import get_session
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.models.products import Product, ProductSize, Sale
from magazyn.models.printing import LabelQueue
from magazyn.services import order_cancel
from magazyn.services.order_status import add_order_status


@pytest.fixture
def alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(order_cancel, "send_critical_alert", lambda *args: sent.append(args))
    return sent


def _order(order_id, *statuses, platform="allegro", sold=True, **fields):
    with get_session() as db:
        product = Product(category="Szelki", brand="Truelove", series=order_id, color="Czarny")
        db.add(product)
        db.flush()
        size = ProductSize(product_id=product.id, size="M", quantity=4, barcode=f"b-{order_id}")
        db.add(size)
        db.add(Order(order_id=order_id, platform=platform, **fields))
        db.flush()
        db.add(OrderProduct(order_id=order_id, name="Szelki", quantity=1, product_size_id=size.id))
        if sold:
            db.add(Sale(product_id=product.id, size="M", quantity=1, order_id=order_id,
                        sale_date="2026-01-01"))
        for status in statuses:
            db.add(OrderStatusLog(order_id=order_id, status=status))
        db.add(LabelQueue(order_id=order_id, label_data="x", ext="pdf", status="queued"))
        return size.id


def _state(order_id, size_id):
    with get_session() as db:
        last = (
            db.query(OrderStatusLog)
            .filter_by(order_id=order_id)
            .order_by(OrderStatusLog.id.desc())
            .first()
        )
        queued = db.query(LabelQueue).filter_by(order_id=order_id).count()
        return last.status, db.get(ProductSize, size_id).quantity, queued


def test_cancel_restores_stock_once_and_removes_label(app, alerts):
    with app.app_context():
        size_id = _order("c1", "pobrano", "wydrukowano", "spakowano")
        for _ in range(2):
            with get_session() as db:
                order_cancel.apply_external_status(db, "c1", "anulowano", notes="test")
        assert _state("c1", size_id) == ("anulowano", 5, 0)
        assert len(alerts) == 1


def test_cancel_before_sale_does_not_add_stock(app, alerts):
    with app.app_context():
        size_id = _order("c2", "pobrano", sold=False)
        with get_session() as db:
            order_cancel.apply_external_status(db, "c2", "anulowano", notes="test")
        assert _state("c2", size_id) == ("anulowano", 4, 0)
        assert alerts == []


def test_cancel_after_shipping_waits_for_the_return(app, alerts):
    with app.app_context():
        size_id = _order("c3", "wyslano")
        with get_session() as db:
            order_cancel.apply_external_status(db, "c3", "anulowano", notes="test")
        assert _state("c3", size_id) == ("anulowano", 4, 0)


def test_alert_is_not_sent_when_cancel_is_rolled_back(app, alerts):
    with app.app_context():
        _order("c4", "spakowano")
        with pytest.raises(RuntimeError):
            with get_session() as db:
                order_cancel.apply_external_status(db, "c4", "anulowano", notes="test")
                raise RuntimeError
        assert alerts == []


@pytest.mark.parametrize("woo_status", ["cancelled", "failed", "refunded"])
def test_shop_cancellation_reaches_warehouse(app, alerts, woo_status):
    from magazyn.services.woo_order_sync import import_woo_order

    with app.app_context():
        size_id = _order("woo_77", "pobrano", platform="shop", external_order_id="77")
        result = import_woo_order({"id": 77, "status": woo_status})
        assert result["cancelled"] is True
        assert _state("woo_77", size_id) == ("anulowano", 5, 0)


@pytest.mark.parametrize(
    "last, new, accepted",
    [
        ("anulowano", "wydrukowano", False),
        ("anulowano", "wyslano", False),
        ("anulowano", "zwrot", True),
        ("zwrot", "dostarczono", False),
        ("zwrot", "anulowano", False),
        ("blad_druku", "wydrukowano", True),
        ("problem_z_dostawa", "dostarczono", True),
    ],
)
def test_terminal_statuses(app, last, new, accepted):
    with app.app_context():
        _order("t1", last)
        with get_session() as db:
            assert (add_order_status(db, "t1", new, send_email=False) is not None) is accepted


def test_late_payment_brings_back_order_cancelled_as_unpaid(app, alerts):
    with app.app_context():
        size_id = _order("p1", "nieoplacone", "anulowano", sold=False)
        with get_session() as db:
            order_cancel.apply_external_status(db, "p1", "pobrano", notes="test")
        assert _state("p1", size_id)[0] == "pobrano"


def _refund(monkeypatch, refunded, **fields):
    from magazyn.woocommerce_api import refunds

    calls = []
    monkeypatch.setattr(refunds, "list_order_refunds", lambda *_a, **_k: refunded)
    monkeypatch.setattr(
        refunds,
        "create_order_refund",
        lambda order_id, **kw: calls.append((order_id, kw["amount"])) or {"success": True},
    )
    _order("woo_88", "pobrano", platform="shop", external_order_id="88", **fields)
    with get_session() as db:
        return order_cancel.process_cancel_refund(db.get(Order, "woo_88"), ""), calls


def test_shop_order_is_refunded_in_the_shop(app, monkeypatch):
    with app.app_context():
        (ok, _), calls = _refund(monkeypatch, [], payment_done=Decimal("100"))
        assert ok and calls == [("88", Decimal("100"))]


def test_shop_refund_is_not_repeated(app, monkeypatch):
    with app.app_context():
        (ok, _), calls = _refund(monkeypatch, [{"amount": "100.00"}], payment_done=Decimal("100"))
        assert ok and calls == []


def test_allegro_cancel_refund_uses_the_same_command_id(app, monkeypatch):
    from magazyn.settings_store import settings_store

    ids = []
    monkeypatch.setattr(
        order_cancel.allegro_api,
        "initiate_refund",
        lambda **kw: ids.append(kw["command_id"]) or (True, "ok", None),
    )
    with app.app_context():
        settings_store.update({"ALLEGRO_ACCESS_TOKEN": "t"})
        _order("a1", "pobrano", external_order_id="cf-a1")
        for _ in range(2):
            with get_session() as db:
                order_cancel.process_cancel_refund(db.get(Order, "a1"), "")
    assert len(ids) == 2 and ids[0] == ids[1]
