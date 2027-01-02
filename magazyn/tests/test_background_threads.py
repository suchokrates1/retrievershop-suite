"""Watki tla przezywaja bledy, a ich stan przezywa restart."""

import logging
import threading
from datetime import datetime

import pytest

import magazyn.services.print_agent_runtime as print_agent_runtime
from magazyn import allegro_ads_scheduler, price_report_scheduler
from magazyn.allegro_token_refresher import AllegroTokenRefresher
from magazyn.config import settings
from magazyn.db import get_session
from magazyn.label_agent import LabelAgent
from magazyn.models.price_reports import PriceReport
from magazyn.services import app_runtime, price_report_admin
from magazyn.services.print_agent_config import AgentConfig
from magazyn.services.price_report_processing import next_report_to_run, request_report
from magazyn.services.runtime import BackgroundThreadRuntime
from magazyn.settings_store import settings_store

FRIDAY = datetime(2026, 7, 3, 16, 5)


def test_thread_restarts_after_exception():
    runtime = BackgroundThreadRuntime(
        name="t", logger=logging.getLogger("t"), restart_delay=0.01
    )
    recovered = threading.Event()
    calls = []

    def target():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("baza niedostepna")
        recovered.set()

    runtime.start(target, already_running_message="", started_message="")
    assert recovered.wait(5)
    assert len(calls) == 3


def test_token_refresher_survives_database_error(app, monkeypatch):
    refresher = AllegroTokenRefresher(error_backoff_initial=0.01, error_backoff_max=0.01)
    recovered = threading.Event()
    calls = []

    def seconds():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("baza niedostepna")
        recovered.set()
        refresher._stop_event.set()
        return 100

    monkeypatch.setattr(refresher, "_seconds_until_refresh", seconds)
    thread = threading.Thread(target=refresher._run, daemon=True)
    thread.start()
    assert recovered.wait(5)
    thread.join(5)
    assert not thread.is_alive()


def test_one_failed_start_does_not_stop_the_others(monkeypatch):
    started = []
    names = [
        "start_token_refresher", "start_order_sync_scheduler", "start_price_report_scheduler",
        "start_promo_scheduler", "start_billing_types_scheduler", "start_allegro_ads_scheduler",
    ]
    for name in names:
        monkeypatch.setattr(app_runtime, name, lambda *_a, _n=name: started.append(_n))

    def broken():
        raise OSError("brak pliku")

    monkeypatch.setattr(app_runtime, "start_token_refresher", broken)
    app_runtime.start_gunicorn_worker_runtime(object(), logging.getLogger("t"), 1)
    assert started == names[1:]


def test_agent_takes_over_settings_saved_by_another_worker(app, tmp_path):
    with app.app_context():
        before = settings_store.get("PRINTER_NAME")
        agent = LabelAgent(AgentConfig.from_settings(settings), settings)
        try:
            settings_store.update({"PRINTER_NAME": "nowa-drukarka"})
            agent.refresh_config()
            assert agent.config.printer_name == "nowa-drukarka"
            assert "nowa-drukarka" in str(vars(agent.printer))
        finally:
            settings_store.update({"PRINTER_NAME": before})


def _reports():
    with get_session() as db:
        return [(row.id, row.status) for row in db.query(PriceReport).order_by(PriceReport.id)]


def test_only_one_report_is_active(app):
    with app.app_context():
        first, created = request_report()
        again, created_again = request_report()
        assert created and not created_again and first == again
        result = price_report_admin.start_manual_report()
        assert result.category == "warning"
        assert _reports() == [(first, "pending")]


def test_abandoned_reports_are_closed_and_newest_runs(app):
    with app.app_context():
        with get_session() as db:
            for status in ("running", "pending", "running"):
                db.add(PriceReport(status=status, items_total=0, items_checked=0))
        report_id, checked = next_report_to_run()
        assert checked == 0
        assert [status for _, status in _reports()] == ["interrupted", "interrupted", "running"]
        assert _reports()[-1][0] == report_id


def test_weekly_report_is_requested_once_per_friday(app):
    with app.app_context():
        price_report_scheduler.request_weekly_report(FRIDAY.replace(hour=15))
        assert _reports() == []
        price_report_scheduler.request_weekly_report(FRIDAY)
        with get_session() as db:
            db.query(PriceReport).update({"status": "completed"})
        price_report_scheduler.request_weekly_report(FRIDAY.replace(hour=20))
        assert len(_reports()) == 1


def test_ads_sync_date_is_kept_in_database(app):
    with app.app_context():
        allegro_ads_scheduler._save_run_date("2026-07-03")
        assert allegro_ads_scheduler._last_run_date() == "2026-07-03"


@pytest.mark.parametrize("kind", ["weekly", "monthly"])
def test_periodic_report_is_not_repeated_after_restart(kind, monkeypatch):
    from magazyn.services.print_agent_reports import PrintAgentReportService

    monkeypatch.setattr(
        PrintAgentReportService,
        "get_period_summary",
        lambda *args, **kwargs: {"products_sold": 1, "total_revenue": 1, "real_profit": 1},
    )

    state, sent = {}, []
    config = print_agent_runtime.agent.config.with_updates(
        enable_weekly_reports=kind == "weekly", enable_monthly_reports=kind == "monthly"
    )
    for _ in range(2):  # kazdy obieg to nowy obiekt, jak po restarcie
        PrintAgentReportService(
            logger=logging.getLogger("t"),
            config_provider=lambda: config,
            send_report=lambda *args, **kwargs: sent.append(args),
            load_state=state.get,
            save_state=state.__setitem__,
            now=lambda *_a: datetime(2026, 6, 1, 12, 0),
        ).send_periodic_reports()
    assert len(sent) == 1
