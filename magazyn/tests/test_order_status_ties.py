"""Statusy z ta sama chwila zapisu: obowiazuje ten dodany pozniej."""

import re
from datetime import datetime
from pathlib import Path

import pytest

from magazyn.db import get_session
from magazyn.domain.order_status_query import latest_status_log_ids
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.repositories.order_repository import OrderRepository
from magazyn.services import order_cancel, order_item_edit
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


def test_lista_zamowien_filtruje_po_jednym_statusie(app):
    _order("pobrano", "wydrukowano")
    with get_session() as db:
        repo = OrderRepository(db)

        def ids(status):
            return [o.order_id for o in repo._apply_status_filter(db.query(Order), status)]

        assert ids("wydrukowano") == ["ord_tie"]
        assert ids("pobrano") == []
        assert repo.latest_status("ord_tie").status == "wydrukowano"


def test_pozniejszy_czas_wygrywa_z_wyzszym_id(app):
    _order("wydrukowano")
    with get_session() as db:
        db.add(OrderStatusLog(order_id="ord_tie", status="pobrano", timestamp=datetime(2026, 12, 1)))
        db.flush()
        latest = db.query(OrderStatusLog).filter(OrderStatusLog.id.in_(latest_status_log_ids()))
        assert [log.status for log in latest] == ["wydrukowano"]


@pytest.mark.parametrize("module", [order_cancel, order_item_edit])
def test_biezacy_status_przy_edycji_i_anulowaniu(app, module):
    _order("pobrano", "wydrukowano")
    with get_session() as db:
        assert module._current_order_status(db, "ord_tie") == "wydrukowano"


def test_zapytania_nie_wybieraja_statusu_po_samym_czasie():
    root = Path(__file__).resolve().parents[1]
    bad = re.compile(
        r"max\(OrderStatusLog\.timestamp\)"
        r"|order_by\((?:desc\()?OrderStatusLog\.timestamp(?:\.(?:asc|desc)\(\))?\)+"
        r"(?!\s*,)"
    )
    found = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "tests" not in path.parts and "migrations" not in path.parts
        and bad.search(path.read_text(encoding="utf-8"))
    ]
    assert found == []
