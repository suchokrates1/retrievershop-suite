"""Agent druku: jedno zle zamowienie, limit prob i chwilowe awarie przewoznikow."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import requests

from magazyn.db import get_session
from magazyn.inpost_api.shipx import InpostShipxClient, InpostShipxError
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.services import label_agent_loop
from magazyn.services.label_agent_loop import run_print_iteration
from magazyn.services.print_agent_errors import ApiError
from magazyn.services.print_agent_orders import collect_printable_orders
from magazyn.services.print_agent_runtime_shipments import (
    get_order_packages_from_shipment_management,
)
from magazyn.services.print_agent_status import set_print_error_status
from magazyn.services.woo_inpost_labels import get_woo_inpost_packages

LOG = logging.getLogger("test")


def _add_order(order_id):
    with get_session() as db:
        db.add(Order(order_id=order_id, platform="allegro", date_add=int(time.time())))
        db.flush()
        db.add(OrderStatusLog(order_id=order_id, status="pobrano"))


def _printable(now):
    return [order["order_id"] for order in collect_printable_orders(now=lambda: now)]


def test_czwarta_proba_druku_sie_nie_odbywa(app):
    _add_order("allegro_proby")
    now = datetime.now()
    attempts = 0
    for _ in range(20):
        if _printable(now):
            attempts += 1
            set_print_error_status("allegro_proby", "zly adres", LOG, now=now)
            assert _printable(now) == []
        now += timedelta(hours=2)
    assert attempts == 3


def test_reczny_powrot_do_pobrano_daje_nowe_proby(app):
    _add_order("allegro_reset")
    now = datetime.now()
    for _ in range(3):
        set_print_error_status("allegro_reset", "zly adres", LOG, now=now)
    assert _printable(now + timedelta(days=1)) == []
    with get_session() as db:
        db.add(OrderStatusLog(
            order_id="allegro_reset", status="pobrano", timestamp=now + timedelta(days=1)
        ))
    assert _printable(now + timedelta(days=1)) == ["allegro_reset"]


def test_wyjatek_jednego_zamowienia_nie_blokuje_nastepnego(monkeypatch):
    processed = []
    processor = Mock()

    def process(order, queue, printed):
        if order["order_id"] == "zle":
            raise KeyError("size")
        processed.append(order["order_id"])

    processor.process.side_effect = process
    agent = MagicMock()
    agent.storage.load_printed_orders.return_value = []
    agent._retry.return_value = [{"order_id": "zle"}, {"order_id": "dobre"}]
    printing = Mock()
    monkeypatch.setattr(label_agent_loop, "order_processor", lambda _agent: processor)
    monkeypatch.setattr(label_agent_loop, "process_queue", printing)

    run_print_iteration(agent)

    assert processed == ["dobre"]
    assert processor.handle_unexpected_error.call_args.args[0] == "zle"
    printing.assert_called_once()


def _stored_shipment(details):
    saved = {"sm_shipment:allegro_a": "sm-1"}
    create = Mock(return_value=[{"shipment_id": "sm-2"}])
    result = get_order_packages_from_shipment_management(
        "allegro_a",
        load_state_value=saved.get,
        save_state_value=saved.__setitem__,
        get_shipment_details=details,
        create_allegro_shipment=create,
        logger=Mock(),
    )
    return result, saved, create


def _http_error(status):
    return requests.HTTPError("x", response=SimpleNamespace(status_code=status))


def test_chwilowy_blad_allegro_nie_kasuje_numeru_przesylki():
    saved = {"sm_shipment:allegro_a": "sm-1"}
    create = Mock()
    for error in (_http_error(503), requests.ConnectionError("x")):
        with pytest.raises(ApiError):
            get_order_packages_from_shipment_management(
                "allegro_a",
                load_state_value=saved.get,
                save_state_value=saved.__setitem__,
                get_shipment_details=Mock(side_effect=error),
                create_allegro_shipment=create,
                logger=Mock(),
            )
    assert saved["sm_shipment:allegro_a"] == "sm-1"
    create.assert_not_called()


@pytest.mark.parametrize(
    "details",
    [Mock(side_effect=_http_error(404)), Mock(return_value={"status": "CANCELLED"})],
)
def test_nieistniejaca_lub_anulowana_przesylka_jest_tworzona_od_nowa(details):
    result, saved, create = _stored_shipment(details)
    assert result == [{"shipment_id": "sm-2"}]
    create.assert_called_once()


class FakeShipX:
    """ShipX na poziomie HTTP: przesylka czeka na wykup oferty i numer."""

    def __init__(self, *, polls_to_number=1):
        self.shipments = {}
        self.create_error = None
        self.polls_to_number = polls_to_number
        self.bought = []

    def request(self, method, url, *, json=None, **_kwargs):
        path = url.split("/v1", 1)[1]
        if method == "POST" and path.endswith("/shipments"):
            number = str(700 + len(self.shipments))
            self.shipments[number] = {
                "id": number, "reference": json["reference"], "status": "created",
                "offers": [{"id": 5, "status": "available"}],
            }
            if self.create_error:
                error, self.create_error = self.create_error, None
                raise error
            return self._response(self.shipments[number])
        if path.endswith("/shipments"):
            return self._response({"items": list(reversed(self.shipments.values()))})
        shipment = self.shipments[path.split("/")[2]]
        if path.endswith("/buy"):
            shipment["offers"][0]["status"] = "bought"
            shipment["status"] = "confirmed"
            self.bought.append(shipment["id"])
        elif shipment["status"] == "confirmed":
            self.polls_to_number -= 1
            if self.polls_to_number <= 0:
                shipment["tracking_number"] = "620000000000000000000007"
        return self._response(shipment)

    def get(self, url, **_kwargs):
        return SimpleNamespace(status_code=200, content=b"%PDF-1.4", text="")

    @staticmethod
    def _response(payload):
        return SimpleNamespace(
            status_code=200, content=b"{}", json=lambda: json.loads(json.dumps(payload))
        )


@pytest.fixture
def shipx(app, monkeypatch):
    fake = FakeShipX()
    monkeypatch.setattr("magazyn.inpost_api.shipx.requests.request", fake.request)
    monkeypatch.setattr("magazyn.inpost_api.shipx.requests.get", fake.get)
    monkeypatch.setattr("magazyn.inpost_api.shipx.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        InpostShipxClient, "__init__",
        lambda self: self.__dict__.update(token="t", organization_id="1", timeout=5),
    )
    fake.tracking = Mock()
    monkeypatch.setattr("magazyn.woocommerce_api.WooClient", Mock())
    monkeypatch.setattr("magazyn.woocommerce_api.orders.update_order_tracking", fake.tracking)
    return fake


def _woo_agent(state):
    def save(key, value):
        state.pop(key, None)
        if value is not None:
            state[key] = value

    return SimpleNamespace(
        logger=MagicMock(),
        last_order_data={"order_id": "woo_1", "customer": "Jan Test", "delivery_point_id": "LEG01"},
        storage=SimpleNamespace(load_state_value=state.get, save_state_value=save),
    )


def test_ponowienie_inpost_wykupuje_przesylke_i_zapisuje_prawdziwy_numer(shipx):
    shipx.shipments["700"] = {
        "id": "700", "reference": "woo_1", "status": "created",
        "offers": [{"id": 5, "status": "available"}],
    }
    packages = get_woo_inpost_packages(_woo_agent({"inpost_shipment:woo_1": "700"}), "woo_1")
    assert shipx.bought == ["700"]
    assert packages[0]["waybill"] == "620000000000000000000007"
    assert packages[0]["courier_package_nr"] == "620000000000000000000007"
    assert shipx.tracking.call_args.kwargs["tracking_number"] == "620000000000000000000007"
    assert len(shipx.shipments) == 1


def test_brak_numeru_inpost_to_blad_a_nie_numer_wewnetrzny(shipx, monkeypatch):
    shipx.polls_to_number = 10**9
    clock = iter(range(0, 10**6, 10))
    monkeypatch.setattr("magazyn.inpost_api.shipx.time.time", lambda: next(clock))
    state = {}
    with pytest.raises(ApiError, match="numeru"):
        get_woo_inpost_packages(_woo_agent(state), "woo_1")
    assert state["inpost_shipment:woo_1"] == "700"
    shipx.tracking.assert_not_called()


def test_timeout_przy_tworzeniu_inpost_nie_tworzy_drugiej_przesylki(shipx):
    shipx.create_error = requests.ReadTimeout("x")
    state = {}
    with pytest.raises(ApiError):
        get_woo_inpost_packages(_woo_agent(state), "woo_1")
    packages = get_woo_inpost_packages(_woo_agent(state), "woo_1")
    assert packages[0]["shipment_id"] == "700"
    assert len(shipx.shipments) == 1


def test_blad_sieci_shipx_jest_zwyklym_bledem_api(shipx, monkeypatch):
    monkeypatch.setattr(
        "magazyn.inpost_api.shipx.requests.request",
        Mock(side_effect=requests.ConnectTimeout("x")),
    )
    with pytest.raises(InpostShipxError) as error:
        InpostShipxClient().get_shipment("1")
    assert error.value.uncertain is False


def test_o_druku_decyduje_swiezosc_statusu_nie_data_zakupu(app):
    old = int((datetime.now() - timedelta(days=12)).timestamp())
    with get_session() as db:
        for order_id, status_age in (("allegro_oplacone_pozno", 0), ("allegro_porzucone", 12)):
            db.add(Order(order_id=order_id, platform="allegro", date_add=old))
            db.flush()
            db.add(OrderStatusLog(
                order_id=order_id,
                status="pobrano",
                timestamp=datetime.now() - timedelta(days=status_age),
            ))
    assert _printable(datetime.now()) == ["allegro_oplacone_pozno"]


def test_ponowny_wydruk_nie_uzywa_adresu_innego_klienta(shipx):
    agent = _woo_agent({})
    assert get_woo_inpost_packages(agent, "woo_2") == []
    assert shipx.shipments == {}
