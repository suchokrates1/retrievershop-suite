"""Etykiety InPost ShipX dla zamowien WooCommerce (print agent)."""

from __future__ import annotations

import base64
from datetime import datetime
from typing import Any, Dict, List


_CREATING_PREFIX = "creating:"


def get_woo_inpost_packages(agent, order_id: str) -> List[Dict[str, Any]]:
    """Utworz lub pobierz etykiete InPost ShipX dla zamowienia WooCommerce.

    ``shipment_id`` zapisywany jest natychmiast po utworzeniu przesylki
    (przed oczekiwaniem na etykiete), zeby retry agenta nie tworzylo duplikatow.
    """
    from ..inpost_api import InpostShipxError, create_shipment_and_label
    from ..inpost_api.shipx import InpostShipxClient
    from ..woocommerce_api import WooClient, WooClientError
    from ..woocommerce_api.orders import update_order_tracking
    from .print_agent_errors import ApiError

    state_key = f"inpost_shipment:{order_id}"
    stored = agent.storage.load_state_value(state_key)
    order_data = getattr(agent, "last_order_data", None) or {}
    has_order_data = str(order_data.get("order_id") or "") == str(order_id)
    if not has_order_data:
        # Dane poprzedniego zamowienia agenta to adres innego klienta.
        order_data = {"order_id": order_id}

    shipment_id = stored
    if stored and stored.startswith(_CREATING_PREFIX):
        # Poprzednia proba przerwala sie przy tworzeniu. Przesylka moze juz istniec.
        try:
            found = InpostShipxClient().find_shipment_by_reference(order_id)
        except InpostShipxError as exc:
            raise ApiError(str(exc)) from exc
        shipment_id = str(found["id"]) if found else None
        if shipment_id:
            agent.storage.save_state_value(state_key, shipment_id)
    if not shipment_id and not has_order_data:
        agent.logger.warning("Woo %s: nie ma jeszcze przesylki InPost", order_id)
        return []
    if shipment_id:
        agent.logger.info("Woo %s: dokanczam przesylke InPost %s", order_id, shipment_id)
    else:
        agent.storage.save_state_value(
            state_key, _CREATING_PREFIX + datetime.now().isoformat(timespec="seconds")
        )

    def _persist_shipment_id(new_shipment_id: str) -> None:
        agent.storage.save_state_value(state_key, new_shipment_id)
        agent.logger.info("Woo %s: zapisano InPost shipment_id=%s", order_id, new_shipment_id)

    try:
        result = create_shipment_and_label(
            order_data,
            on_shipment_created=_persist_shipment_id,
            shipment_id=shipment_id,
        )
    except InpostShipxError as exc:
        agent.logger.error("InPost ShipX blad dla %s: %s", order_id, exc)
        current = agent.storage.load_state_value(state_key) or ""
        if current.startswith(_CREATING_PREFIX) and not exc.uncertain:
            agent.storage.save_state_value(state_key, None)
        raise ApiError(str(exc)) from exc

    shipping_cost = result.get("shipping_cost")
    if shipping_cost is not None:
        try:
            from decimal import Decimal

            from ..db import get_session
            from ..domain.shop_shipping import store_seller_shipping_on_order
            from ..models.orders import Order

            with get_session() as db:
                order = db.get(Order, order_id)
                if order is not None:
                    store_seller_shipping_on_order(
                        order,
                        Decimal(str(shipping_cost)),
                        source="api",
                    )
                    db.commit()
                    # Odśwież cache zysku po poznaniu realnego kosztu wysyłki
                    try:
                        from ..domain.financial import FinancialCalculator
                        from ..settings_store import settings_store

                        FinancialCalculator(db, settings_store).refresh_order_profit_cache(
                            order,
                            trace_label="woo-label-shipping",
                        )
                        db.commit()
                    except Exception as profit_exc:
                        agent.logger.warning(
                            "Woo %s: nie odswiezono zysku po etykiecie: %s",
                            order_id,
                            profit_exc,
                        )
        except Exception as exc:
            agent.logger.warning(
                "Woo %s: nie zapisano kosztu wysylki %s: %s",
                order_id,
                shipping_cost,
                exc,
            )

    label_b64 = base64.b64encode(result["label_pdf"]).decode("ascii")

    woo_numeric = str(order_id).removeprefix("woo_")
    try:
        update_order_tracking(
            WooClient(),
            woo_numeric,
            tracking_number=result["waybill"],
            carrier="InPost",
        )
    except (WooClientError, Exception) as exc:
        agent.logger.warning("Nie zaktualizowano trackingu Woo dla %s: %s", order_id, exc)

    return [
        {
            "shipment_id": result["shipment_id"],
            "waybill": result["waybill"],
            "waybills": [result["waybill"]],
            "carrier_id": "INPOST",
            "courier_code": "INPOST",
            "courier_package_nr": result["waybill"],
            "label_pdf_b64": label_b64,
            "label_ext": "pdf",
        }
    ]


__all__ = ["get_woo_inpost_packages"]
