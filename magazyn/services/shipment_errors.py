"""Bledy etykiet i przesylek do panelu statystyk.

Jeden otwarty wpis na zamowienie: kolejne proby go aktualizuja, wydruk zamyka.
"""

from __future__ import annotations

from datetime import datetime

from ..models.orders import Order
from ..models.shipments import ShipmentError

ERROR_LABELS = {
    "incomplete_receiver": "Brak danych odbiorcy",
    "shipment_rejected": "Przewoźnik odrzucił przesyłkę",
    "label_missing": "Brak etykiety",
    "print_failed": "Błąd drukowania",
    "unexpected": "Inny błąd",
}


def error_label(error_type: str | None) -> str:
    return ERROR_LABELS.get(error_type or "", error_type or ERROR_LABELS["unexpected"])


def record_shipment_error(db, order_id: str, error_type: str, message: str) -> None:
    error = _open_errors(db, order_id).first()
    if error is None:
        order = db.query(Order).filter_by(order_id=order_id).first()
        if order is None:
            return
        error = ShipmentError(
            order_id=order_id,
            delivery_method=order.delivery_method,
            resolved=False,
            created_at=datetime.now(),
        )
        db.add(error)
    error.error_type = error_type
    error.error_message = message


def resolve_shipment_errors(db, order_id: str) -> None:
    _open_errors(db, order_id).update({"resolved": True}, synchronize_session="fetch")


def _open_errors(db, order_id: str):
    return db.query(ShipmentError).filter_by(order_id=order_id, resolved=False)


__all__ = ["ERROR_LABELS", "error_label", "record_shipment_error", "resolve_shipment_errors"]
