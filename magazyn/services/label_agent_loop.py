"""Petla pracy i raporty runtime agenta etykiet."""

from __future__ import annotations

from datetime import datetime

from ..agent.allegro_sync import AllegroSyncService
from ..metrics import PRINT_AGENT_ITERATION_SECONDS, PRINT_LABEL_ERRORS_TOTAL
from ..notifications import send_report
from . import label_agent_integrations as integrations
from .print_agent_errors import ApiError
from .print_agent_order_processor import PrintOrderProcessor
from .print_agent_queue import PrintQueueProcessor
from .print_agent_reports import PrintAgentReportService


def report_service(agent) -> PrintAgentReportService:
    return PrintAgentReportService(
        logger=agent.logger,
        config_provider=lambda: agent.config,
        send_report=send_report,
        load_state=agent.storage.load_state_value,
        save_state=agent.storage.save_state_value,
    )


def process_queue(agent) -> None:
    storage = agent.storage
    PrintQueueProcessor(
        logger=agent.logger,
        is_quiet_time=agent.is_quiet_time,
        load_queue=storage.load_queue,
        claim=storage.claim_queued_print,
        print_started_at=storage.print_started_at,
        return_to_queue=storage.return_to_queue,
        remove_from_queue=storage.remove_from_queue,
        notify_messenger=agent.notifier.send_messenger_message,
        print_label=lambda data, extension, order_id: integrations.print_label(
            agent, data, extension, order_id
        ),
        errors_total=PRINT_LABEL_ERRORS_TOTAL,
        now=lambda: datetime.now(),
    ).process()


def order_processor(agent) -> PrintOrderProcessor:
    notifier = agent.notifier
    return PrintOrderProcessor(
        logger=agent.logger,
        set_last_order_data=lambda data: setattr(agent, "last_order_data", data),
        retry=agent._retry,
        get_order_packages=lambda order_id: integrations.get_order_packages(agent, order_id),
        collect_order_labels=integrations.label_service(agent).collect_order_labels,
        enqueue_order=agent.storage.enqueue_order,
        should_send_error_notification=notifier.should_send_error_notification,
        send_label_error_notification=notifier.send_label_error_notification,
        increment_error_notification=notifier.increment_error_notification,
        errors_total=PRINT_LABEL_ERRORS_TOTAL,
        now=lambda: datetime.now(),
    )


def allegro_sync_service(agent) -> AllegroSyncService:
    return AllegroSyncService(
        db_file=agent.config.db_file,
        settings=agent.settings,
        save_state_callback=agent.storage.save_state_value,
    )


def agent_loop(agent) -> None:
    while not agent._stop_event.is_set():
        try:
            run_print_iteration(agent)
        except Exception as exc:
            agent.logger.error("[BLAD ITERACJI GLOWNEJ] %s", exc, exc_info=True)
            PRINT_LABEL_ERRORS_TOTAL.labels(stage="loop").inc()
        agent._stop_event.wait(agent.config.poll_interval)


def run_print_iteration(agent) -> None:
    loop_start = datetime.now()
    storage = agent.storage
    agent._heartbeat_lock.write_heartbeat()
    agent.refresh_config()
    storage.clean_old_printed_orders(agent.config.printed_expiry_days)
    printed = {entry["order_id"]: entry["printed_at"] for entry in storage.load_printed_orders()}
    queue = storage.load_queue()

    try:
        try:
            orders = agent._retry(
                integrations.get_orders,
                agent,
                stage="orders",
                retry_exceptions=(ApiError,),
            )
        except ApiError as exc:
            agent.logger.error("Blad pobierania zamowien: %s", exc)
            PRINT_LABEL_ERRORS_TOTAL.labels(stage="loop").inc()
            orders = []
        processor = order_processor(agent)
        for order in orders:
            try:
                processor.process(order, queue, printed)
            except Exception as exc:
                processor.handle_unexpected_error(str(order.get("order_id") or ""), exc)
    except Exception as exc:
        agent.logger.error("[BLAD PETLI ZAMOWIEN] %s", exc)
        PRINT_LABEL_ERRORS_TOTAL.labels(stage="loop").inc()

    # Jedno miejsce druku: po dopisaniu nowych etykiet, z zajeciem zamowienia.
    process_queue(agent)
    storage.update_queue_metrics(storage.load_queue())
    duration = (datetime.now() - loop_start).total_seconds()
    PRINT_AGENT_ITERATION_SECONDS.observe(duration)
    agent._heartbeat_lock.write_heartbeat()


__all__ = [
    "agent_loop",
    "allegro_sync_service",
    "order_processor",
    "process_queue",
    "report_service",
    "run_print_iteration",
]
