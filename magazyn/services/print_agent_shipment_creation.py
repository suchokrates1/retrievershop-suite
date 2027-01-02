"""Tworzenie przesylek Allegro Shipment Management dla agenta drukowania."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Dict, List, Optional

from ..allegro_api.shipment_management import AllegroShipmentError
from .allegro_error_text import human_reason_from_exception
from .print_agent_errors import IncompleteReceiverData, ShipmentRejected
from .print_agent_shipments import (
    build_additional_services,
    build_cod_payload,
    build_packages,
    build_receiver,
    build_sender,
    hydrate_receiver_from_checkout,
    is_receiver_ready,
)
from .shipment_waybills import extract_waybills_from_shipment_details

# Wysylam z Allegro dodaje tracking ALLEGRO automatycznie — reczny POST zwraca 422.
SKIP_MANUAL_TRACKING_CARRIER_IDS = frozenset({"ALLEGRO"})


class PrintShipmentCreator:
    """Buduje payload i tworzy shipment w Allegro Shipment Management."""

    def __init__(
        self,
        *,
        logger: logging.Logger,
        settings_store: Any,
        fetch_order_detail: Callable[[str], Dict[str, Any]],
        resolve_delivery_service_id: Callable[[str], Optional[str]],
        resolve_carrier_id: Callable[[str], Optional[str]],
        create_shipment: Callable[..., Dict[str, Any]],
        wait_for_shipment_creation: Callable[[str], Dict[str, Any]],
        get_shipment_details: Callable[[str], Dict[str, Any]],
        add_shipment_tracking: Callable[..., Any],
        update_fulfillment_status: Callable[[str, str], Any],
        load_state_value: Callable[[str], Optional[str]],
        save_state_value: Callable[[str, Optional[str]], None],
        get_create_command_status: Callable[[str], Dict[str, Any]],
    ):
        self.logger = logger
        self.settings_store = settings_store
        self.fetch_order_detail = fetch_order_detail
        self.resolve_delivery_service_id = resolve_delivery_service_id
        self.resolve_carrier_id = resolve_carrier_id
        self.create_shipment = create_shipment
        self.wait_for_shipment_creation = wait_for_shipment_creation
        self.get_shipment_details = get_shipment_details
        self.add_shipment_tracking = add_shipment_tracking
        self.update_fulfillment_status = update_fulfillment_status
        self.load_state_value = load_state_value
        self.save_state_value = save_state_value
        self.get_create_command_status = get_create_command_status

    def create(
        self,
        order_id: str,
        checkout_form_id: str,
        order_data: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        if not order_data or order_data.get("order_id") != order_id:
            self.logger.error("Brak danych zamowienia %s do utworzenia przesylki", order_id)
            return []

        delivery_method = order_data.get("delivery_method", "") or order_data.get("shipping", "")
        delivery_method_id, delivery_method = self._resolve_delivery_method(
            order_id,
            checkout_form_id,
            delivery_method,
            order_data,
        )
        if not delivery_method_id:
            self.logger.error(
                "Nie mozna ustalic delivery_method_id dla metody '%s' (zamowienie %s)",
                delivery_method,
                order_id,
            )
            return []

        if not is_receiver_ready(order_data):
            raise IncompleteReceiverData(
                order_id,
                "brak telefonu/imienia/adresu po hydracji z checkout-form",
            )

        carrier_id = self.resolve_carrier_id(delivery_method)
        try:
            return self._create_shipment_payload(
                order_id,
                checkout_form_id,
                order_data,
                delivery_method_id,
                carrier_id,
            )
        except IncompleteReceiverData:
            raise
        except Exception as exc:
            if self._is_receiver_validation_error(exc):
                raise IncompleteReceiverData(
                    order_id,
                    "Allegro odrzucilo dane odbiorcy (VALIDATION_ERROR)",
                ) from exc
            human = human_reason_from_exception(exc)
            self._log_creation_error(order_id, exc)
            if human:
                raise ShipmentRejected(order_id, human) from exc
            return []

    def _resolve_delivery_method(
        self,
        order_id: str,
        checkout_form_id: str,
        delivery_method: str,
        order_data: Dict[str, Any],
    ) -> tuple[Optional[str], str]:
        delivery_method_id = None
        try:
            allegro_detail = self.fetch_order_detail(checkout_form_id)
            hydrate_receiver_from_checkout(order_data, allegro_detail)
            allegro_delivery = (allegro_detail.get("delivery") or {}).get("method") or {}
            delivery_method_id = allegro_delivery.get("id")
            if not delivery_method:
                delivery_method = allegro_delivery.get("name", "")
            self.logger.info(
                "Pobrano delivery_method_id=%s z checkout-form (Allegro Standard/SMART) "
                "dla zamowienia %s (metoda: %s)",
                delivery_method_id,
                order_id,
                delivery_method,
            )
        except IncompleteReceiverData:
            raise
        except Exception as exc:
            self.logger.warning(
                "Nie mozna pobrac delivery.method.id z Allegro API dla %s: %s",
                checkout_form_id,
                exc,
            )

        if delivery_method_id:
            return delivery_method_id, delivery_method

        self.logger.warning(
            "Uzyto fallback _resolve_delivery_service_id dla zamowienia %s "
            "(delivery_method='%s') - checkout form nie zwrocil delivery.method.id",
            order_id,
            delivery_method,
        )
        return self.resolve_delivery_service_id(delivery_method), delivery_method

    def _create_shipment_payload(
        self,
        order_id: str,
        checkout_form_id: str,
        order_data: Dict[str, Any],
        delivery_method_id: str,
        carrier_id: Optional[str],
    ) -> List[Dict[str, Any]]:
        command_key = shipment_command_key(order_id)
        command_id = self.load_state_value(command_key)
        shipment_id = None
        if command_id:
            command_id, shipment_id = self._check_previous_command(order_id, command_id)
        if not shipment_id:
            shipment_id = self._send_create_command(
                order_id,
                command_id or str(uuid.uuid4()),
                order_data,
                delivery_method_id,
                carrier_id,
            )

        # Zapis od razu, zanim pobierzemy etykietę. Drugi proces widzi id
        # i nie zakłada kolejnej przesyłki, nawet gdy dalszy krok padnie.
        self.save_state_value(f"sm_shipment:{order_id}", shipment_id)
        self.save_state_value(command_key, None)

        waybill, waybills = self._load_waybills(shipment_id)
        self._sync_tracking_and_fulfillment(
            checkout_form_id,
            order_id,
            carrier_id,
            waybill,
        )

        self.logger.info(
            "Utworzono przesylke %s (waybill: %s) dla zamowienia %s",
            shipment_id,
            waybill,
            order_id,
        )
        return [
            {
                "shipment_id": shipment_id,
                "waybill": waybill,
                "waybills": waybills,
                "carrier_id": carrier_id or "",
                "courier_code": carrier_id or "",
                "courier_package_nr": waybill,
            }
        ]

    def _check_previous_command(
        self, order_id: str, command_id: str
    ) -> tuple[Optional[str], Optional[str]]:
        """Los polecenia z przerwanej proby: (id do uzycia, id gotowej przesylki)."""
        try:
            result = self.get_create_command_status(command_id)
        except Exception as exc:
            if getattr(getattr(exc, "response", None), "status_code", None) == 404:
                return command_id, None  # nie dotarlo, mozna wyslac to samo
            raise
        status = result.get("status")
        if status == "SUCCESS" and result.get("shipmentId"):
            self.logger.info("Przesylka dla %s powstala w poprzedniej probie", order_id)
            return command_id, result["shipmentId"]
        if status == "ERROR":
            return None, None
        raise TimeoutError(f"Allegro nadal tworzy przesylke (commandId={command_id})")

    def _send_create_command(
        self,
        order_id: str,
        command_id: str,
        order_data: Dict[str, Any],
        delivery_method_id: str,
        carrier_id: Optional[str],
    ) -> str:
        command_key = shipment_command_key(order_id)
        packages, reference_number = build_packages(order_data.get("products", []))
        # Przed wyslaniem: po zerwanym polaczeniu pytamy o to polecenie,
        # zamiast zakladac i oplacac druga przesylke.
        self.save_state_value(command_key, command_id)
        try:
            self.create_shipment(
                delivery_method_id=delivery_method_id,
                sender=build_sender(self.settings_store),
                receiver=build_receiver(order_data),
                packages=packages,
                cash_on_delivery=build_cod_payload(order_data),
                reference_number=reference_number,
                additional_services=build_additional_services(carrier_id),
                command_id=command_id,
            )
            shipment_id = self.wait_for_shipment_creation(command_id).get("shipmentId")
        except Exception as exc:
            if _is_final_rejection(exc):
                self.save_state_value(command_key, None)
            raise
        if not shipment_id:
            raise RuntimeError(f"Brak shipmentId po utworzeniu (commandId={command_id})")
        return shipment_id

    def _load_waybills(self, shipment_id: str) -> tuple[str, list[str]]:
        try:
            details = self.get_shipment_details(shipment_id)
            waybills = extract_waybills_from_shipment_details(details)
            if waybills:
                return waybills[0], waybills
        except Exception as exc:
            self.logger.warning(
                "Nie mozna pobrac szczegolow przesylki %s: %s",
                shipment_id,
                exc,
            )
        return "", []

    def _sync_tracking_and_fulfillment(
        self,
        checkout_form_id: str,
        order_id: str,
        carrier_id: Optional[str],
        waybill: str,
    ) -> None:
        if waybill and carrier_id and carrier_id not in SKIP_MANUAL_TRACKING_CARRIER_IDS:
            try:
                self.add_shipment_tracking(
                    checkout_form_id,
                    carrier_id=carrier_id,
                    waybill=waybill,
                )
            except Exception as exc:
                self.logger.warning(
                    "Nie mozna dodac trackingu %s do zamowienia %s: %s",
                    waybill,
                    order_id,
                    exc,
                )
        elif waybill and carrier_id in SKIP_MANUAL_TRACKING_CARRIER_IDS:
            self.logger.debug(
                "Pomijam reczne dodanie trackingu %s dla %s (carrier=%s dodawany przez WzA)",
                waybill,
                order_id,
                carrier_id,
            )

        try:
            self.update_fulfillment_status(checkout_form_id, "PROCESSING")
        except Exception as exc:
            self.logger.warning(
                "Nie mozna zmienic statusu fulfillment dla %s: %s",
                order_id,
                exc,
            )

    def _is_receiver_validation_error(self, exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        if response is None:
            return False
        try:
            errors = (response.json() or {}).get("errors") or []
        except Exception:
            return False
        for error in errors:
            path = str(error.get("path") or "")
            if path.startswith("input.receiver."):
                return True
        return False

    def _log_creation_error(self, order_id: str, exc: Exception) -> None:
        self.logger.error("Blad tworzenia przesylki dla zamowienia %s: %s", order_id, exc)
        response = getattr(exc, "response", None)
        if response is None:
            return

        try:
            error_body = response.json()
            errors = error_body.get("errors", [])
            for error in errors:
                self.logger.error(
                    "  SM API error: path=%s code=%s message=%s userMessage=%s",
                    error.get("path"),
                    error.get("code"),
                    error.get("message"),
                    error.get("userMessage"),
                )
            if not errors:
                self.logger.error("  SM API response body: %s", response.text[:500])
        except Exception:
            self.logger.error("  SM API response body: %s", response.text[:500])


def shipment_command_key(order_id: str) -> str:
    return f"sm_command:{order_id}"


def _is_final_rejection(exc: Exception) -> bool:
    """Allegro odmowilo, wiec przesylka na pewno nie powstanie z tego polecenia."""
    if isinstance(exc, AllegroShipmentError):
        return True
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 409, 429)


__all__ = ["PrintShipmentCreator", "shipment_command_key"]
