"""Scheduler raportow cenowych.

Jedyne miejsce, ktore uruchamia raport. Co minute:
1. w piatek od 16:00 zleca raport tygodniowy (raz na piatek),
2. bierze zlecony albo przerwany raport i sprawdza oferty partiami.

Dziala w jednym workerze gunicorna, a strona tylko dopisuje zlecenie do bazy,
wiec dwa workery nie moga prowadzic dwoch raportow naraz.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Optional

from .db import get_session
from .models.price_reports import PriceReport
from .services.agent_state import read_state, write_state
from .services.price_report_checker import check_single_offer
from .services.price_report_notifications import send_price_report_notification
from .services.price_report_processing import (
    finalize_report,
    get_unchecked_offers,
    mark_sibling_offers,
    next_report_to_run,
    request_report,
    save_report_item,
)
from .services.price_report_worker import run_report_worker
from .services.runtime import BackgroundThreadRuntime

logger = logging.getLogger(__name__)

_scheduler_thread: Optional[threading.Thread] = None
_runtime = BackgroundThreadRuntime(name="PriceReportScheduler", logger=logger)
_stop_event = _runtime.stop_event

FRIDAY_START_HOUR = 16
LAST_WEEKLY_KEY = "last_weekly_price_report"
BATCH_SIZE = 5
# Odstep miedzy partiami chroni przed blokada po stronie Allegro.
MIN_BATCH_DELAY = 3 * 60
MAX_BATCH_DELAY = 6 * 60


def sync_allegro_offers_before_report() -> None:
    """Synchronizuje oferty z Allegro przed pierwsza partia raportu."""
    try:
        from .allegro_sync import sync_offers

        result = sync_offers()
        logger.info("Oferty przed raportem zsynchronizowane: %s", result)
    except Exception as exc:
        logger.error("Blad synchronizacji ofert przed raportem: %s", exc)


def request_weekly_report(now: datetime) -> None:
    if now.weekday() != 4 or now.hour < FRIDAY_START_HOUR:
        return
    today = now.date().isoformat()
    with get_session() as db:
        if read_state(db, LAST_WEEKLY_KEY) == today:
            return
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if db.query(PriceReport.id).filter(PriceReport.created_at >= midnight).first():
            # Raport zlecony dzis recznie wystarczy za tygodniowy.
            write_state(db, LAST_WEEKLY_KEY, today)
            return
    report_id, created = request_report()
    with get_session() as db:
        write_state(db, LAST_WEEKLY_KEY, today)
    logger.info("Raport tygodniowy: #%s (%s)", report_id, "nowy" if created else "juz w toku")


def run_waiting_report(app) -> None:
    """Wykonaj zlecony lub przerwany raport. Wraca dopiero po jego zakonczeniu."""
    with app.app_context():
        report = next_report_to_run()
        if report is None:
            return
        report_id, already_checked = report
        if not already_checked:
            sync_allegro_offers_before_report()

    from .scripts.price_checker_ws import CDP_HOST, CDP_PORT_PRICE_CHECK

    run_report_worker(
        app,
        report_id,
        stop_event=_stop_event,
        log=logger,
        batch_size=BATCH_SIZE,
        min_batch_delay=MIN_BATCH_DELAY,
        max_batch_delay=MAX_BATCH_DELAY,
        mark_sibling_offers=mark_sibling_offers,
        get_unchecked_offers=get_unchecked_offers,
        check_single_offer=check_single_offer,
        save_report_item=save_report_item,
        finalize_report=finalize_report,
        send_report_notification=lambda finished_id: send_price_report_notification(
            finished_id, log=logger
        ),
        cdp_host=CDP_HOST,
        cdp_port=CDP_PORT_PRICE_CHECK,
    )


def _scheduler_main(app) -> None:
    logger.info("Scheduler raportow cenowych uruchomiony")
    while not _stop_event.is_set():
        with app.app_context():
            request_weekly_report(datetime.now())
        run_waiting_report(app)
        _stop_event.wait(60)
    logger.info("Scheduler raportow cenowych zatrzymany")


def start_price_report_scheduler(app) -> None:
    """Uruchamia scheduler raportow cenowych."""
    global _scheduler_thread

    _runtime.start(
        _scheduler_main,
        app,
        already_running_message="Scheduler juz uruchomiony",
        started_message="Uruchomiono scheduler raportow cenowych",
    )
    _scheduler_thread = _runtime.thread
