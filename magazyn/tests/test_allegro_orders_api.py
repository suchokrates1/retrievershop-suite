"""Zamowienia Allegro: pobranie, zamiana na nasz format i reczna synchronizacja."""

from __future__ import annotations

import copy

import pytest

from magazyn.allegro_api import orders as api
from magazyn.db import get_session
from magazyn.domain.order_status_query import latest_status
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.services.order_allegro_sync import sync_orders_from_allegro_api
from magazyn.services.order_sync import sync_order_from_data
from magazyn.tests.test_allegro_client import FakeResponse, http  # noqa: F401

FORM = {
    "id": "c1",
    "status": "READY_FOR_PROCESSING",
    "messageToSeller": "Prosze zapakowac na prezent",
    "buyer": {"login": "kupujacy", "email": "k@example.com"},
    "payment": {
        "type": "ONLINE", "finishedAt": "2026-12-01T10:05:00Z", "paidAmount": {"amount": "212.99"},
    },
    "fulfillment": {"status": "NEW"},
    "delivery": {
        "address": {
            "firstName": "Jan", "lastName": "Testowy", "street": "Testowa 1", "city": "Legnica",
            "zipCode": "59-220", "countryCode": "PL", "phoneNumber": "+48000000000",
        },
        "method": {"name": "Allegro Paczkomaty InPost"},
        "pickupPoint": {
            "id": "LEG01A", "name": "Paczkomat LEG01A",
            "address": {"street": "Punktowa 2", "zipCode": "59-220", "city": "Legnica"},
        },
        "cost": {"amount": "12.99"},
    },
    "invoice": {
        "required": True,
        "address": {
            "street": "Firmowa 3", "city": "Legnica", "zipCode": "59-220",
            "company": {"name": "Firma Testowa", "taxId": "0000000000"},
        },
    },
    "lineItems": [
        {
            "offer": {"id": "111", "name": "Szelki", "external": {"id": "SKU-1"}},
            "quantity": 2, "price": {"amount": "100.00"}, "boughtAt": "2026-12-01T10:01:00Z",
        },
        {
            "offer": {"id": "222", "name": "Smycz"},
            "quantity": 1, "price": {"amount": "50.00"}, "boughtAt": "2026-12-01T10:00:00Z",
        },
    ],
    "summary": {"totalToPay": {"amount": "212.99", "currency": "PLN"}},
}


def _form(**changes):
    return {**copy.deepcopy(FORM), **changes}


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setattr("magazyn.allegro_api.client.current_access_token", lambda: "t")


def test_filtry_listy(http):  # noqa: F811
    http.answers.append(FakeResponse(200, {"checkoutForms": []}))
    api.fetch_allegro_orders(
        limit=500, status=["BOUGHT"], fulfillment_status=["NEW"],
        bought_after="a", bought_before="b", updated_after="c", updated_before="d",
    )
    assert http.calls[0][2]["params"] == {
        "limit": 100, "offset": 0, "status": ["BOUGHT"], "fulfillment.status": ["NEW"],
        "lineItems.boughtAt.gte": "a", "lineItems.boughtAt.lte": "b",
        "updatedAt.gte": "c", "updatedAt.lte": "d",
    }


def test_wszystkie_zamowienia_strona_po_stronie(http):  # noqa: F811
    page = [{"id": str(number)} for number in range(100)]
    http.answers.extend([
        FakeResponse(200, {"checkoutForms": page, "totalCount": 101}),
        FakeResponse(200, {"checkoutForms": page[:1], "totalCount": 101}),
    ])
    progress = []
    assert len(api.fetch_all_allegro_orders(
        progress_callback=lambda done, total: progress.append((done, total))
    )) == 101
    assert progress == [(100, 101), (101, 101)]


def test_paginacja_konczy_na_limicie_allegro(monkeypatch):
    offsets = []

    def fetch(*, limit, offset, **_dates):
        offsets.append(offset)
        return {"checkoutForms": [{}] * limit, "totalCount": 20000}

    monkeypatch.setattr(api, "fetch_allegro_orders", fetch)
    assert len(api.fetch_all_allegro_orders()) == 10000
    assert offsets[-1] == 9900


def test_formularz_na_dane_zamowienia():
    data = api.parse_allegro_order_to_data(FORM)
    expected = {
        "order_id": "allegro_c1", "external_order_id": "c1", "customer": "Jan Testowy",
        "user_login": "kupujacy", "confirmed": True, "date_add": 1796119200,
        "date_confirmed": 1796119500, "delivery_price": 12.99, "payment_done": 212.99,
        "payment_method": "Przelew online", "payment_method_cod": False,
        "delivery_point_id": "LEG01A", "delivery_point_address": "Punktowa 2",
        "invoice_company": "Firma Testowa", "want_invoice": True,
        "user_comments": "Prosze zapakowac na prezent",
    }
    assert {key: data[key] for key in expected} == expected
    assert [(p["auction_id"], p["sku"], p["quantity"]) for p in data["products"]] == [
        ("111", "SKU-1", 2), ("222", None, 1),
    ]


def test_niepelny_formularz_nie_przerywa():
    data = api.parse_allegro_order_to_data({
        "id": "c2",
        "payment": {"type": "CASH_ON_DELIVERY", "finishedAt": "zle", "paidAmount": {"amount": "x"}},
        "delivery": {"cost": {"amount": "x"}},
        "lineItems": [{"offer": None}],
    })
    assert data["payment_method_cod"] is True
    assert data["payment_done"] is data["delivery_price"] is data["date_add"] is None


@pytest.mark.parametrize(
    "data, expected",
    [
        ({"_allegro_status": "CANCELLED"}, "anulowano"),
        ({"_allegro_status": "READY_FOR_PROCESSING", "_allegro_fulfillment_status": "CANCELLED"},
         "anulowano"),
        ({"_allegro_status": "FILLED_IN"}, "nieoplacone"),
        ({"_allegro_status": "FILLED_IN", "payment_done": "zle"}, "nieoplacone"),
        ({"_allegro_status": "FILLED_IN", "payment_method_cod": True}, "pobrano"),
        ({"_allegro_status": "READY_FOR_PROCESSING", "_allegro_fulfillment_status": "NEW"},
         "pobrano"),
        ({"_allegro_fulfillment_status": "SENT"}, "wyslano"),
    ],
)
def test_status_wewnetrzny(data, expected):
    assert api.get_allegro_internal_status(data) == expected


def test_reczna_synchronizacja(app, monkeypatch):
    with get_session() as db:
        db.add(Order(order_id="allegro_stare", platform="allegro", email="moj@example.com"))
        db.flush()
        db.add(OrderStatusLog(order_id="allegro_stare", status="wydrukowano"))
    forms = [
        _form(),
        _form(id="stare", fulfillment={"status": "SENT"}),
        {"id": "zepsute", "lineItems": [None]},
    ]
    monkeypatch.setattr(api, "fetch_all_allegro_orders", lambda: forms)

    with get_session() as db:
        result = sync_orders_from_allegro_api(db, sync_order_from_data=sync_order_from_data)
    assert (result.synced, result.updated, result.skipped, result.total) == (1, 1, 1, 3)
    assert "1 nowych, 1 zaktualizowanych, 1 pominieto" in result.message

    with get_session() as db:
        new = db.get(Order, "allegro_c1")
        assert new.want_invoice is True
        assert new.customer_token
        assert db.query(OrderProduct).filter_by(order_id="allegro_c1").count() == 2
        assert latest_status(db, "allegro_c1") == "pobrano"
        old = db.get(Order, "allegro_stare")
        assert (old.email, old.user_login) == ("moj@example.com", "kupujacy")
        assert old.external_order_id == "stare"
        assert latest_status(db, "allegro_stare") == "wyslano"


def test_ponowny_zapis_nie_kasuje_przesylki(app):
    data = api.parse_allegro_order_to_data(FORM)
    with get_session() as db:
        order = sync_order_from_data(db, data)
        order.courier_code = "INPOST"
        order.delivery_package_nr = "NR1"
    with get_session() as db:
        sync_order_from_data(db, {**data, "order_id": "inny-numer"})
    with get_session() as db:
        order = db.query(Order).one()
        assert (order.courier_code, order.delivery_package_nr) == ("INPOST", "NR1")
        assert db.query(OrderStatusLog).count() == 1
