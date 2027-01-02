import logging

import pytest
from requests import Response
from requests.exceptions import HTTPError

from magazyn.db import get_session
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.services import order_fulfillment_sync as sync


@pytest.fixture
def shipped_order(app):
    with app.app_context():
        with get_session() as db:
            db.add(Order(order_id="allegro_old", external_order_id="old", platform="allegro"))
            db.add(OrderStatusLog(order_id="allegro_old", status="wyslano"))
        yield


def _allegro_answers(monkeypatch, status_code):
    def fetch(_order_id):
        response = Response()
        response.status_code = status_code
        raise HTTPError("Allegro", response=response)

    monkeypatch.setattr(sync, "fetch_allegro_order_detail", fetch)


def test_order_gone_from_allegro_is_not_an_error(shipped_order, monkeypatch, caplog):
    _allegro_answers(monkeypatch, 404)
    with caplog.at_level(logging.INFO):
        stats = sync.sync_allegro_fulfillment()
    assert (stats["missing"], stats["errors"], stats["checked"]) == (1, 0, 0)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_other_allegro_failure_is_counted(shipped_order, monkeypatch):
    _allegro_answers(monkeypatch, 500)
    stats = sync.sync_allegro_fulfillment()
    assert (stats["missing"], stats["errors"]) == (0, 1)
