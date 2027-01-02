"""Reguly uzywane w wielu miejscach aplikacji: pobranie, kwoty, sklep, ostatni status."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from magazyn.db import get_session
from magazyn.domain.cod import is_cod, is_cod_order, order_sale_price
from magazyn.domain.money import decimal_or, money, money_or
from magazyn.domain.order_status_query import latest_status, latest_statuses_map
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.settings_store import settings_store


@pytest.mark.parametrize(
    "flag, method, expected",
    [
        (True, None, True),
        ("1", "", True),
        ("0", "Płatność za pobraniem", True),
        (False, "Pobranie", True),
        (None, "cash on delivery", True),
        ("0", "Przelewy24", False),
        (None, None, False),
    ],
)
def test_pobranie(flag, method, expected):
    assert is_cod_order(flag, method) is expected
    assert is_cod(SimpleNamespace(payment_method_cod=flag, payment_method=method)) is expected


def _order(**values):
    return SimpleNamespace(**{
        "payment_method_cod": False, "payment_method": "", "payment_done": None,
        "delivery_price": Decimal("10.50"),
        "products": [SimpleNamespace(price_brutto=Decimal("20"), quantity=2)], **values,
    })


def test_cena_sprzedazy_zamowienia():
    assert order_sale_price(_order(payment_done=Decimal("33"))) == Decimal("33")
    assert order_sale_price(_order()) == 0
    assert order_sale_price(_order(payment_method_cod=True)) == Decimal("50.50")


def test_kwoty():
    assert money("1.005") == Decimal("1.01")
    assert money(None) == 0
    with pytest.raises(ArithmeticError):
        money("abc")
    assert money_or("abc", Decimal("5")) == 5
    assert decimal_or("1.2345") == Decimal("1.2345")
    assert decimal_or(None, Decimal("2")) == 2


def test_ostatni_status_przy_rownym_czasie(app):
    now = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with get_session() as db:
        db.add_all([Order(order_id="a"), Order(order_id="b"), Order(order_id="c")])
        db.flush()
        for order_id, status in (("a", "pobrano"), ("b", "pobrano"), ("a", "wydrukowano")):
            db.add(OrderStatusLog(order_id=order_id, status=status, timestamp=now))
            db.flush()
    with get_session() as db:
        assert latest_status(db, "a") == "wydrukowano"
        assert latest_status(db, "c", "pobrano") == "pobrano"
        assert latest_status(db, "c") is None
        assert latest_statuses_map(db, ["a", "b", "c"]) == {"a": "wydrukowano", "b": "pobrano"}


def _signature(body: bytes) -> str:
    return hmac.new(b"sekret", body, hashlib.sha256).hexdigest()


@pytest.mark.parametrize(
    "headers, allowed",
    [
        ({"Authorization": "Bearer sekret"}, True),
        ({"Authorization": "Bearer inny"}, False),
        ({"Authorization": "Bearer zażółć"}, False),
        ({"X-RS-Mail-Signature": _signature(b"{}")}, True),
        ({"X-RS-Invoice-Signature": "sha256=" + _signature(b"{}")}, True),
        ({"X-RS-Mail-Signature": _signature(b"inna tresc")}, False),
        ({}, False),
    ],
)
def test_autoryzacja_sklepu(client, headers, allowed):
    settings_store.update({"NEWSLETTER_MAIL_SECRET": "sekret"})
    headers = {key: value.encode("utf-8").decode("latin-1") for key, value in headers.items()}
    response = client.post(
        "/api/shop-mail/newsletter-welcome", data=b"{}",
        content_type="application/json", headers=headers,
    )
    assert response.status_code == (400 if allowed else 401)


def test_sklep_bez_sekretu_odmawia(client):
    settings_store.update({
        "NEWSLETTER_MAIL_SECRET": None, "WOO_WEBHOOK_SECRET": None,
        "WOO_RETURN_WEBHOOK_SECRET": None,
    })
    response = client.post(
        "/api/shop-mail/newsletter-welcome", data=b"{}", headers={"Authorization": "Bearer "}
    )
    assert response.status_code == 401
