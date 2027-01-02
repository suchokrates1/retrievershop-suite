"""Zamowienia, przesylki, etykiety i druk agenta etykiet."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from ..allegro_api import fetch_allegro_order_detail, shipment_management
from ..allegro_api.fulfillment import (
    add_shipment_tracking,
    get_shipment_tracking_numbers,
    update_fulfillment_status,
)
from ..domain.order_platform import is_woo_order
from ..metrics import PRINT_LABEL_ERRORS_TOTAL, PRINT_LABELS_TOTAL
from ..settings_store import settings_store
from .print_agent_errors import ApiError, PrintError, PrintOutcomeUnknown
from .print_agent_labels import PrintLabelService
from .print_agent_orders import collect_printable_orders
from .print_agent_runtime_shipments import (
    get_order_packages_from_shipment_management,
    resolve_delivery_service_from_api,
)
from .print_agent_shipment_creation import PrintShipmentCreator
from .print_agent_shipments import resolve_carrier_id
from .printing import PrintCommandError, PrintOutcomeUnknownError
from .woo_inpost_labels import get_woo_inpost_packages


def get_orders(agent) -> List[Dict[str, Any]]:
    try:
        return collect_printable_orders(log=agent.logger)
    except Exception as exc:
        agent.logger.error("Blad pobierania zamowien z bazy: %s", exc)
        raise ApiError(str(exc)) from exc


def get_order_packages(agent, order_id: str) -> List[Dict[str, Any]]:
    """Przesylki zamowienia. Gdy ich nie ma, zostaja utworzone."""
    if is_woo_order(order_id):
        return get_woo_inpost_packages(agent, order_id)

    return get_order_packages_from_shipment_management(
        order_id,
        load_state_value=agent.storage.load_state_value,
        save_state_value=agent.storage.save_state_value,
        get_shipment_details=shipment_management.get_shipment_details,
        create_allegro_shipment=(
            lambda order, checkout_form: create_allegro_shipment(agent, order, checkout_form)
        ),
        logger=agent.logger,
        claim_shipment=agent.storage.claim_state_value,
        list_order_shipments=get_shipment_tracking_numbers,
    )


def create_allegro_shipment(agent, order_id: str, checkout_form_id: str) -> List[Dict[str, Any]]:
    creator = PrintShipmentCreator(
        logger=agent.logger,
        settings_store=settings_store,
        fetch_order_detail=fetch_allegro_order_detail,
        resolve_delivery_service_id=lambda delivery_method: resolve_delivery_service_from_api(
            delivery_method,
            get_delivery_services=shipment_management.get_delivery_services,
            logger=agent.logger,
        ),
        resolve_carrier_id=resolve_carrier_id,
        create_shipment=shipment_management.create_shipment,
        wait_for_shipment_creation=shipment_management.wait_for_shipment_creation,
        get_shipment_details=shipment_management.get_shipment_details,
        add_shipment_tracking=add_shipment_tracking,
        update_fulfillment_status=update_fulfillment_status,
        load_state_value=agent.storage.load_state_value,
        save_state_value=agent.storage.save_state_value,
        get_create_command_status=shipment_management.get_create_command_status,
    )
    return creator.create(order_id, checkout_form_id, agent.last_order_data)


def label_service(agent) -> PrintLabelService:
    return PrintLabelService(
        logger=agent.logger,
        get_shipment_label=shipment_management.get_shipment_label,
        cancel_shipment=shipment_management.cancel_shipment,
        create_shipment=(
            lambda order, checkout_form: create_allegro_shipment(agent, order, checkout_form)
        ),
        fetch_label=lambda courier_code, package_id: get_label(agent, courier_code, package_id),
        retry=agent._retry,
        errors_total=PRINT_LABEL_ERRORS_TOTAL,
    )


def get_label(agent, courier_code: str, package_id: str) -> Tuple[str, str]:
    return label_service(agent).get_label(courier_code, package_id)


def print_label(agent, base64_data: str, extension: str, order_id: str) -> None:
    try:
        # CupsPrinter czeka na zakończenie joba CUPS; przy hangu: cancel +
        # disable/enable + jeden auto-retry (patrz CUPS_JOB_TIMEOUT_SECONDS).
        agent.printer.print_label_base64(base64_data, extension)
        agent.logger.info("Label printed (CUPS job completed) order_id=%s", order_id)
        PRINT_LABELS_TOTAL.inc()
    except PrintOutcomeUnknownError as exc:
        PRINT_LABEL_ERRORS_TOTAL.labels(stage="print").inc()
        raise PrintOutcomeUnknown(str(exc)) from exc
    except PrintCommandError as exc:
        PRINT_LABEL_ERRORS_TOTAL.labels(stage="print").inc()
        raise PrintError(str(exc)) from exc
    except PrintError:
        raise
    except Exception as exc:
        agent.logger.error("Błąd drukowania: %s", exc)
        PRINT_LABEL_ERRORS_TOTAL.labels(stage="print").inc()
        raise PrintError(str(exc)) from exc


def print_test_page(agent) -> bool:
    try:
        agent.printer.print_text("=== TEST PRINT ===\n")
        agent.logger.info("Testowa strona została wysłana do drukarki.")
        return True
    except Exception as exc:
        agent.logger.error("Błąd testowego druku: %s", exc)
        return False


__all__ = [
    "create_allegro_shipment",
    "get_label",
    "get_order_packages",
    "get_orders",
    "label_service",
    "print_label",
    "print_test_page",
]
