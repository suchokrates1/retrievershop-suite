"""Statusy z ta sama chwila zapisu: obowiazuje ten dodany pozniej."""

from datetime import datetime

from magazyn.db import get_session
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.services.order_status import add_order_status

SAME = datetime(2026, 12, 26, 13, 21, 8)


def _order(*statuses):
    with get_session() as db:
        db.add(Order(order_id="ord_tie", platform="allegro"))
        db.flush()
        for status in statuses:
            db.add(OrderStatusLog(order_id="ord_tie", status=status, timestamp=SAME))
            db.flush()


def test_podglad_pokazuje_ostatni_status(client, login, app):
    _order("pobrano", "wydrukowano")
    html = client.get("/order/ord_tie").get_data(as_text=True)
    heading = html[html.index("<h1") if "<h1" in html else html.index("<h2"):]
    assert heading.index("Wydrukowano") < heading.index("Pobrano")


def test_powtorzony_status_nie_tworzy_wpisu(app):
    _order("pobrano", "wydrukowano")
    with get_session() as db:
        assert add_order_status(db, "ord_tie", "wydrukowano", send_email=False) is None
        assert db.query(OrderStatusLog).filter_by(order_id="ord_tie").count() == 2
