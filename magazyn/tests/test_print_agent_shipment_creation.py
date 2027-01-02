"""Testy tworzenia przesylek przez PrintShipmentCreator."""

from unittest.mock import Mock

import pytest
import requests

from magazyn.allegro_api.shipment_management import AllegroShipmentError
from magazyn.services.print_agent_errors import IncompleteReceiverData, ShipmentRejected
from magazyn.services.print_agent_runtime_shipments import (
    get_order_packages_from_shipment_management,
)
from magazyn.services.print_agent_shipment_creation import PrintShipmentCreator


def _creator(**overrides):
    defaults = {
        "logger": Mock(),
        "settings_store": Mock(get=Mock(return_value="")),
        "fetch_order_detail": Mock(),
        "resolve_delivery_service_id": Mock(),
        "resolve_carrier_id": Mock(return_value="INPOST"),
        "create_shipment": Mock(),
        "wait_for_shipment_creation": Mock(),
        "get_shipment_details": Mock(),
        "add_shipment_tracking": Mock(),
        "update_fulfillment_status": Mock(),
        "load_state_value": Mock(return_value=None),
        "save_state_value": Mock(),
        "get_create_command_status": Mock(),
    }
    defaults.update(overrides)
    return PrintShipmentCreator(**defaults)


def _ready_order(order_id="allegro_order-1"):
    return {
        "order_id": order_id,
        "delivery_method": "Allegro Paczkomaty InPost",
        "delivery_fullname": "",
        "phone": "",
        "delivery_point_id": "KRA01A",
        "products": [{"name": "Obroza", "quantity": 1}],
    }


def test_sync_tracking_skips_manual_add_for_allegro_carrier():
    add_tracking = Mock()
    update_fulfillment = Mock()
    creator = _creator(
        add_shipment_tracking=add_tracking,
        update_fulfillment_status=update_fulfillment,
    )

    creator._sync_tracking_and_fulfillment(
        "checkout-uuid",
        "allegro_order-1",
        "ALLEGRO",
        "A004QM65J2",
    )

    add_tracking.assert_not_called()
    update_fulfillment.assert_called_once_with("checkout-uuid", "PROCESSING")


def test_sync_tracking_adds_for_inpost_carrier():
    add_tracking = Mock()
    update_fulfillment = Mock()
    creator = _creator(
        add_shipment_tracking=add_tracking,
        update_fulfillment_status=update_fulfillment,
    )

    creator._sync_tracking_and_fulfillment(
        "checkout-uuid",
        "allegro_order-2",
        "INPOST",
        "620999684080180672519497",
    )

    add_tracking.assert_called_once_with(
        "checkout-uuid",
        carrier_id="INPOST",
        waybill="620999684080180672519497",
    )
    update_fulfillment.assert_called_once_with("checkout-uuid", "PROCESSING")


def test_create_hydrates_receiver_and_calls_shipment_api():
    order_data = _ready_order()
    fetch_detail = Mock(
        return_value={
            "delivery": {
                "method": {
                    "id": "delivery-method-1",
                    "name": "Allegro Paczkomaty InPost",
                },
                "address": {
                    "firstName": "DARIUSZ",
                    "lastName": "ODZIEMCZYK",
                    "phoneNumber": "+48111222333",
                },
                "pickupPoint": {"id": "KRA01A"},
            }
        }
    )
    create_shipment = Mock(return_value={"commandId": "cmd-1"})
    wait_creation = Mock(return_value={"shipmentId": "ship-1"})
    get_details = Mock(return_value={"packages": [{"waybill": "WAYBILL1"}]})
    creator = _creator(
        fetch_order_detail=fetch_detail,
        create_shipment=create_shipment,
        wait_for_shipment_creation=wait_creation,
        get_shipment_details=get_details,
    )

    result = creator.create("allegro_order-1", "checkout-1", order_data)

    assert order_data["delivery_fullname"] == "DARIUSZ ODZIEMCZYK"
    assert order_data["phone"] == "+48111222333"
    create_shipment.assert_called_once()
    receiver = create_shipment.call_args.kwargs["receiver"]
    assert receiver["name"] == "DARIUSZ ODZIEMCZYK"
    assert receiver["phone"] == "+48111222333"
    assert result[0]["shipment_id"] == "ship-1"


def test_create_raises_incomplete_receiver_when_still_missing_after_hydrate():
    order_data = _ready_order()
    fetch_detail = Mock(
        return_value={
            "delivery": {
                "method": {
                    "id": "delivery-method-1",
                    "name": "Allegro Paczkomaty InPost",
                },
                "address": {},
                "pickupPoint": {"id": "KRA01A"},
            }
        }
    )
    create_shipment = Mock()
    creator = _creator(
        fetch_order_detail=fetch_detail,
        create_shipment=create_shipment,
    )

    with pytest.raises(IncompleteReceiverData):
        creator.create("allegro_order-1", "checkout-1", order_data)

    create_shipment.assert_not_called()


def test_create_maps_receiver_validation_error_to_incomplete():
    order_data = _ready_order()
    order_data["delivery_fullname"] = "Jan Kowalski"
    order_data["phone"] = "500600700"
    fetch_detail = Mock(
        return_value={
            "delivery": {
                "method": {"id": "delivery-method-1", "name": "InPost"},
                "address": {
                    "firstName": "Jan",
                    "lastName": "Kowalski",
                    "phoneNumber": "500600700",
                },
                "pickupPoint": {"id": "KRA01A"},
            }
        }
    )
    response = Mock()
    response.json.return_value = {
        "errors": [
            {
                "path": "input.receiver.phone",
                "code": "VALIDATION_ERROR",
                "message": "empty",
            }
        ]
    }
    api_error = Exception("400 Bad Request")
    api_error.response = response
    create_shipment = Mock(side_effect=api_error)
    creator = _creator(
        fetch_order_detail=fetch_detail,
        create_shipment=create_shipment,
    )

    with pytest.raises(IncompleteReceiverData):
        creator.create("allegro_order-1", "checkout-1", order_data)


def test_create_raises_human_reason_when_allegro_rejects_phone():
    order_data = _ready_order()
    order_data["delivery_fullname"] = "Aleksandra Witkowska"
    order_data["phone"] = "+436608227351"
    fetch_detail = Mock(
        return_value={
            "delivery": {
                "method": {"id": "delivery-method-1", "name": "Allegro miniKurier24 InPost"},
                "address": {
                    "firstName": "Aleksandra",
                    "lastName": "Witkowska",
                    "phoneNumber": "+436608227351",
                    "street": "Testowa 1",
                    "city": "Krakow",
                    "zipCode": "30-001",
                },
            }
        }
    )
    creator = _creator(
        fetch_order_detail=fetch_detail,
        create_shipment=Mock(return_value={"commandId": "cmd-phone"}),
        wait_for_shipment_creation=Mock(
            side_effect=AllegroShipmentError(
                [
                    {
                        "path": "receiver.phone",
                        "code": "INTERNAL_VALIDATION_ERROR",
                        "message": "The contact number must be a Polish mobile number.",
                    }
                ],
                command_id="cmd-phone",
            )
        ),
    )

    with pytest.raises(ShipmentRejected) as caught:
        creator.create("allegro_order-1", "checkout-1", order_data)

    assert caught.value.reason == "Numer telefonu musi być polskim numerem komórkowym."


class FakeShipmentApi:
    """Polecenia Allegro: to samo commandId nigdy nie tworzy drugiej przesylki."""

    def __init__(self):
        self.commands = {}
        self.state = {}
        self.lose_response = False

    def create(self, *, command_id, **_kwargs):
        self.commands.setdefault(command_id, f"ship-{len(self.commands) + 1}")
        if self.lose_response:
            self.lose_response = False
            raise requests.ReadTimeout("x")
        return {"commandId": command_id}

    def status(self, command_id):
        if command_id not in self.commands:
            raise requests.HTTPError("x", response=Mock(status_code=404))
        return {"status": "SUCCESS", "shipmentId": self.commands[command_id]}

    def save(self, key, value):
        self.state.pop(key, None)
        if value is not None:
            self.state[key] = value

    def creator(self, **overrides):
        values = {
            "fetch_order_detail": Mock(return_value={"delivery": {"method": {"id": "m"}}}),
            "create_shipment": self.create,
            "wait_for_shipment_creation": self.status,
            "get_create_command_status": self.status,
            "get_shipment_details": Mock(return_value={"packages": [{"waybill": "W"}]}),
            "load_state_value": self.state.get,
            "save_state_value": self.save,
        }
        values.update(overrides)
        return _creator(**values)


def _complete_order():
    return {
        **_ready_order(),
        "delivery_fullname": "Jan Test",
        "phone": "+48111222333",
        "email": "a@example.com",
    }


def test_timeout_nie_tworzy_drugiej_przesylki():
    api = FakeShipmentApi()
    api.lose_response = True
    assert api.creator().create("allegro_order-1", "c", _complete_order()) == []
    result = api.creator().create("allegro_order-1", "c", _complete_order())
    assert result[0]["shipment_id"] == "ship-1"
    assert len(api.commands) == 1
    assert api.state == {"sm_shipment:allegro_order-1": "ship-1"}


def test_polecenie_ktore_nie_dotarlo_idzie_z_tym_samym_id():
    api = FakeShipmentApi()
    api.state["sm_command:allegro_order-1"] = "cmd-stare"
    api.creator().create("allegro_order-1", "c", _complete_order())
    assert list(api.commands) == ["cmd-stare"]


def test_odrzucone_polecenie_dostaje_nowe_id():
    api = FakeShipmentApi()
    rejected = Mock(side_effect=AllegroShipmentError([{"message": "zly adres"}], command_id="x"))
    with pytest.raises(ShipmentRejected):
        api.creator(wait_for_shipment_creation=rejected).create(
            "allegro_order-1", "c", _complete_order()
        )
    assert api.state == {}
    api.creator().create("allegro_order-1", "c", _complete_order())
    assert len(api.commands) == 2


def test_wlasny_numer_listu_po_przerwaniu_nie_blokuje_dokonczenia():
    state = {"sm_command:allegro_a": "cmd"}
    create = Mock(return_value=[{"shipment_id": "ship-1"}])
    result = get_order_packages_from_shipment_management(
        "allegro_a",
        load_state_value=state.get,
        save_state_value=state.__setitem__,
        get_shipment_details=Mock(),
        create_allegro_shipment=create,
        logger=Mock(),
        list_order_shipments=Mock(return_value=[{"waybill": "W"}]),
    )
    assert result == [{"shipment_id": "ship-1"}]
