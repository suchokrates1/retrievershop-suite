"""Synchronizacja zamowien z Allegro przez Events API."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from dateutil import parser as dateparser
from sqlalchemy import select

from ..allegro_api.events import fetch_event_stats, fetch_order_events
from ..allegro_api.orders import (
    fetch_allegro_order_detail,
    get_allegro_internal_status,
    parse_allegro_order_to_data,
)
from ..db import get_session
from ..models.orders import Order, OrderEvent
from ..notifications.alerts import send_critical_alert
from ..settings_store import settings_store
from .agent_state import read_state, write_state
from .order_cancel import apply_external_status
from .order_sync import sync_order_from_data

logger = logging.getLogger(__name__)

IMPORT_EVENT_TYPES = {"BOUGHT", "FILLED_IN", "READY_FOR_PROCESSING"}
CANCEL_EVENT_TYPES = {"BUYER_CANCELLED", "AUTO_CANCELLED"}

# Przebieg jest co 10 minut, wiec alert po okolo godzinie nieudanych prob.
MAX_EVENT_ATTEMPTS = 6
FAILURES_KEY = "allegro_event_failures"


def sync_from_allegro_events(app, *, log: logging.Logger | None = None) -> dict[str, int]:
    """Synchronizuj zamowienia z Allegro przez Events API inkrementalnie."""
    active_logger = log or logger
    stats = {
        "events_fetched": 0,
        "events_stored": 0,
        "orders_synced": 0,
        "orders_cancelled": 0,
        "orders_skipped": 0,
        "errors": 0,
    }

    try:
        last_event_id, initialized = _get_or_initialize_cursor(stats, active_logger)
        if not last_event_id or initialized:
            return stats

        all_events = _fetch_events_since(last_event_id, stats, active_logger)
        stats["events_fetched"] = len(all_events)

        if not all_events:
            active_logger.debug("Allegro Events: brak nowych zdarzen")
            return stats

        active_logger.info("Allegro Events: pobrano %s nowych zdarzen", len(all_events))

        with app.app_context():
            new_last_id = _process_events(all_events, stats, active_logger)

        if new_last_id:
            settings_store.update({"ALLEGRO_LAST_EVENT_ID": new_last_id})
            active_logger.info("Allegro Events: kursor zaktualizowany na %s", new_last_id)

    except Exception as exc:
        active_logger.error("Allegro Events: krytyczny blad: %s", exc, exc_info=True)
        stats["errors"] += 1

    return stats


def _get_or_initialize_cursor(stats: dict[str, int], log: logging.Logger) -> tuple[str | None, bool]:
    last_event_id = settings_store.get("ALLEGRO_LAST_EVENT_ID")
    if last_event_id:
        return last_event_id, False

    log.info("Allegro Events: brak kursora, inicjalizacja na najnowszym zdarzeniu")
    try:
        event_stats = fetch_event_stats()
        latest = event_stats.get("latestEvent", {})
        last_event_id = latest.get("id")
        if last_event_id:
            settings_store.update({"ALLEGRO_LAST_EVENT_ID": last_event_id})
            log.info("Allegro Events: kursor zainicjalizowany na %s", last_event_id)
        else:
            log.warning("Allegro Events: brak zdarzen do inicjalizacji")
        return last_event_id, True
    except Exception as exc:
        log.error("Allegro Events: blad inicjalizacji kursora: %s", exc)
        stats["errors"] += 1
        return None, True


def _fetch_events_since(
    last_event_id: str,
    stats: dict[str, int],
    log: logging.Logger,
    *,
    max_pages: int = 10,
) -> list[dict]:
    all_events = []
    current_from = last_event_id

    for _ in range(max_pages):
        try:
            result = fetch_order_events(from_event_id=current_from, limit=1000)
        except Exception as exc:
            log.error("Allegro Events: blad pobierania zdarzen: %s", exc)
            stats["errors"] += 1
            break

        events = result.get("events", [])
        if not events:
            break

        all_events.extend(events)
        current_from = events[-1].get("id")

        if len(events) < 1000:
            break

    return all_events


def _process_events(
    all_events: list[dict], stats: dict[str, int], log: logging.Logger
) -> str | None:
    """Przetworz zdarzenia, kazde w osobnej transakcji. Zwraca nowy kursor.

    Kursor staje przed pierwszym nieudanym zdarzeniem, wiec zamowienie wroci przy
    nastepnym przebiegu. Pozostale zdarzenia ida dalej i nie powtarzaja sie, bo
    ich id sa zapisane w bazie.
    """
    with get_session() as db:
        stored = set(
            db.scalars(
                select(OrderEvent.allegro_event_id).where(
                    OrderEvent.allegro_event_id.in_([event.get("id") for event in all_events])
                )
            )
        )
        attempts = json.loads(read_state(db, FAILURES_KEY) or "{}")

    imported: set[str] = set()
    failed: dict[str, tuple[int, str]] = {}  # checkout_form_id -> (pozycja, id zdarzenia)
    for position, event in enumerate(all_events):
        checkout_form_id = ((event.get("order") or {}).get("checkoutForm") or {}).get("id")
        if not checkout_form_id or event.get("id") in stored:
            continue
        try:
            _process_event(event, checkout_form_id, imported, stats, log)
            if checkout_form_id in imported:
                failed.pop(checkout_form_id, None)
        except Exception as exc:
            stats["errors"] += 1
            log.error(
                "Allegro Events: blad zdarzenia %s (%s) zamowienia %s: %s",
                event.get("id"), event.get("type"), checkout_form_id, exc,
            )
            failed.setdefault(checkout_form_id, (position, str(event.get("id"))))

    blocking: dict[str, int] = {}
    stop_at = len(all_events)
    for checkout_form_id, (position, event_id) in failed.items():
        count = attempts.get(event_id, 0) + 1
        if count >= MAX_EVENT_ATTEMPTS:
            _alert_abandoned(checkout_form_id, event_id, count, log)
            continue
        blocking[event_id] = count
        stop_at = min(stop_at, position)
    if blocking or attempts:
        with get_session() as db:
            write_state(db, FAILURES_KEY, json.dumps(blocking) if blocking else None)

    return all_events[stop_at - 1].get("id") if stop_at else None


def _process_event(
    event: dict,
    checkout_form_id: str,
    imported: set[str],
    stats: dict[str, int],
    log: logging.Logger,
) -> None:
    event_type = event.get("type", "")
    order_id = f"allegro_{checkout_form_id}"
    if event_type not in IMPORT_EVENT_TYPES | CANCEL_EVENT_TYPES:
        stats["orders_skipped"] += 1
        return

    with get_session() as db:
        if event_type in CANCEL_EVENT_TYPES:
            if db.get(Order, order_id) is None:
                # Anulowane, zanim je pobralismy: nie ma czego anulowac ani zapisac.
                log.info("Allegro Events: anulowano nieznane zamowienie %s", order_id)
                stats["orders_skipped"] += 1
                return
            apply_external_status(
                db, order_id, "anulowano", notes=f"Allegro event: {event_type}"
            )
        elif checkout_form_id not in imported:
            _import_order(db, checkout_form_id, event_type)
        db.add(
            OrderEvent(
                order_id=order_id,
                allegro_event_id=event.get("id", ""),
                event_type=event_type,
                occurred_at=_parse_event_timestamp(event.get("occurredAt", "")),
                payload_json=str(event),
            )
        )
        db.flush()

    stats["events_stored"] += 1
    if event_type in CANCEL_EVENT_TYPES:
        stats["orders_cancelled"] += 1
        log.info("Allegro Events: anulowano zamowienie %s (%s)", checkout_form_id, event_type)
    elif checkout_form_id in imported:
        stats["orders_skipped"] += 1
    else:
        imported.add(checkout_form_id)
        stats["orders_synced"] += 1
        log.info("Allegro Events: zsynchronizowano zamowienie %s", checkout_form_id)


def _import_order(db, checkout_form_id: str, event_type: str) -> None:
    order_data = parse_allegro_order_to_data(fetch_allegro_order_detail(checkout_form_id))
    sync_order_from_data(db, order_data)
    apply_external_status(
        db,
        order_data["order_id"],
        get_allegro_internal_status(order_data),
        notes=f"Allegro event: {event_type}",
    )


def _alert_abandoned(checkout_form_id: str, event_id: str, count: int, log) -> None:
    log.critical("Allegro Events: porzucam zdarzenie %s po %s probach", event_id, count)
    send_critical_alert(
        "Zamowienie Allegro nie zostalo pobrane",
        f"Zamowienie {checkout_form_id} nie weszlo do magazynu po {count} probach. "
        "Pobierz je recznie przyciskiem synchronizacji zamowien.",
    )


def _parse_event_timestamp(value: str) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        return dateparser.isoparse(value)
    except Exception:
        return datetime.now(timezone.utc)


__all__ = ["sync_from_allegro_events"]