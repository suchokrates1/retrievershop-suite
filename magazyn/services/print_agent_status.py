"""Statusy zamowien ustawiane przez agenta drukowania i licznik jego prob."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict

from sqlalchemy import desc

from ..db import get_session
from ..models.orders import OrderStatusLog
from .agent_state import read_state, write_state
from .shipment_errors import record_shipment_error

# Odstep przed druga i kazda nastepna proba. Chwilowa awaria przewoznika
# nie moze zuzyc wszystkich prob w kilka minut.
RETRY_DELAYS = (timedelta(minutes=10), timedelta(hours=1))


def set_print_error_status(
    order_id: str,
    notes: str,
    logger: logging.Logger,
    *,
    error_type: str = "unexpected",
    now: datetime | None = None,
) -> None:
    """Ustaw status blad_druku i policz nieudana probe, bez przerywania petli.

    Gdy status już jest ``blad_druku``, podmienia notatkę. Inaczej kolejna
    próba z konkretnym błędem Allegro zostaje przy pierwszym, ogólnym wpisie.
    """
    try:
        from .order_status import add_order_status

        with get_session() as db:
            last_status = _latest_status(db, order_id)
            if last_status is not None and last_status.status == "blad_druku":
                if (last_status.notes or "") != notes:
                    last_status.notes = notes
            else:
                add_order_status(db, order_id, "blad_druku", notes=notes)
                db.flush()
                last_status = _latest_status(db, order_id)
            if last_status is not None and last_status.status == "blad_druku":
                _count_attempt(db, last_status, now or datetime.now())
                record_shipment_error(db, order_id, error_type, notes)
    except Exception:
        logger.warning(
            "Nie udalo sie ustawic blad_druku dla %s", order_id, exc_info=True
        )


def print_attempt_allowed(
    db,
    error_status: OrderStatusLog,
    *,
    now: datetime,
    max_attempts: int,
) -> bool:
    """Czy agent moze ponowic druk zamowienia w statusie ``blad_druku``."""
    attempts = _attempts(db, error_status)
    return attempts["count"] < max_attempts and now.timestamp() >= attempts["next"]


def _latest_status(db, order_id: str) -> OrderStatusLog | None:
    return (
        db.query(OrderStatusLog)
        .filter(OrderStatusLog.order_id == order_id)
        .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
        .first()
    )


def _attempts(db, error_status: OrderStatusLog) -> Dict[str, Any]:
    """Licznik nalezy do wpisu statusu: reczny powrot do ``pobrano`` go zeruje."""
    raw = read_state(db, _attempts_key(error_status.order_id))
    saved = json.loads(raw) if raw else {}
    if saved.get("status_id") != error_status.id:
        return {"status_id": error_status.id, "count": 0, "next": 0}
    return saved


def _count_attempt(db, error_status: OrderStatusLog, now: datetime) -> None:
    attempts = _attempts(db, error_status)
    attempts["count"] += 1
    delay = RETRY_DELAYS[min(attempts["count"], len(RETRY_DELAYS)) - 1]
    attempts["next"] = (now + delay).timestamp()
    write_state(db, _attempts_key(error_status.order_id), json.dumps(attempts))


def _attempts_key(order_id: str) -> str:
    return f"print_attempts:{order_id}"


__all__ = ["RETRY_DELAYS", "print_attempt_allowed", "set_print_error_status"]
