"""Drukowanie etykiet zapisanych w kolejce agenta.

Stan kolejki jest w bazie i zmienia sie osobno dla kazdego zamowienia, wiec
ani restart, ani rownolegly ponowny wydruk nie gubi cudzych etykiet.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from ..notifications.alerts import send_critical_alert
from .print_agent_errors import PrintOutcomeUnknown
from .print_agent_status import set_print_error_status

# Dluzej niz najdluzszy mozliwy druk (limity czasu w printing.py).
IN_PROGRESS_TIMEOUT = timedelta(minutes=10)


class PrintQueueProcessor:
    """Drukuje zalegle etykiety zapisane w kolejce."""

    def __init__(
        self,
        *,
        logger: logging.Logger,
        is_quiet_time: Callable[[], bool],
        load_queue: Callable[[], List[Dict[str, Any]]],
        claim: Callable[[str], bool],
        print_started_at: Callable[[str], Optional[datetime]],
        return_to_queue: Callable[[str, int], None],
        remove_from_queue: Callable[..., None],
        notify_messenger: Callable[[Dict[str, Any], bool], None],
        print_label: Callable[[str, str, str], None],
        errors_total: Any,
        now: Callable[[], datetime],
        alert: Callable[[str, str], Any] = send_critical_alert,
        max_queue_retries: int = 10,
    ):
        self.logger = logger
        self.is_quiet_time = is_quiet_time
        self.load_queue = load_queue
        self.claim = claim
        self.print_started_at = print_started_at
        self.return_to_queue = return_to_queue
        self.remove_from_queue = remove_from_queue
        self.notify_messenger = notify_messenger
        self.print_label = print_label
        self.errors_total = errors_total
        self.now = now
        self.alert = alert
        self.max_queue_retries = max_queue_retries

    def process(self) -> None:
        if self.is_quiet_time():
            return
        for order_id, items in self._group_by_order(self.load_queue()).items():
            try:
                self._process_order(order_id, items)
            except Exception as exc:
                self.logger.error("Blad kolejki druku dla %s: %s", order_id, exc, exc_info=True)
                self.errors_total.labels(stage="queue").inc()

    @staticmethod
    def _group_by_order(queue: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for item in queue:
            grouped.setdefault(item["order_id"], []).append(item)
        return grouped

    def _process_order(self, order_id: str, items: List[Dict[str, Any]]) -> None:
        if any(item.get("status") == "in_progress" for item in items):
            self._check_interrupted(order_id, items)
            return
        if not self.claim(order_id):
            self.logger.info("Etykiete %s drukuje juz inny proces", order_id)
            return

        order_data = items[0].get("last_order_data") or {}
        try:
            for item in items:
                self.print_label(item["label_data"], item.get("ext") or "pdf", order_id)
                self.remove_from_queue(order_id, item["label_data"])
        except PrintOutcomeUnknown as exc:
            self._give_up(order_id, order_data, f"Nie wiadomo, czy etykieta sie wydrukowala: {exc}")
            return
        except Exception as exc:
            self._handle_failure(order_id, items, order_data, exc)
            return
        self.remove_from_queue(order_id)
        self.notify_messenger(order_data, True)

    def _check_interrupted(self, order_id: str, items: List[Dict[str, Any]]) -> None:
        """Druk przerwany restartem. Ponowienie w ciemno daloby druga etykiete."""
        started = self.print_started_at(order_id)
        if started is not None and self.now() - started < IN_PROGRESS_TIMEOUT:
            return
        self._give_up(
            order_id,
            items[0].get("last_order_data") or {},
            "Druk przerwany restartem, nie wiadomo, czy etykieta wyszla",
        )

    def _handle_failure(
        self,
        order_id: str,
        items: List[Dict[str, Any]],
        order_data: Dict[str, Any],
        exc: Exception,
    ) -> None:
        attempt = (items[0].get("retry_count") or 0) + 1
        self.errors_total.labels(stage="queue").inc()
        self.logger.error(
            "Blad druku %s (proba %d/%d): %s", order_id, attempt, self.max_queue_retries, exc
        )
        if attempt >= self.max_queue_retries:
            self._give_up(order_id, order_data, f"Blad drukowania po {attempt} probach: {exc}")
        else:
            self.return_to_queue(order_id, attempt)

    def _give_up(self, order_id: str, order_data: Dict[str, Any], reason: str) -> None:
        """Zdejmij z kolejki i powiedz o tym: status, alert i Messenger."""
        self.logger.error("Zamowienie %s zdjete z kolejki druku: %s", order_id, reason)
        self.errors_total.labels(stage="queue").inc()
        set_print_error_status(order_id, reason, self.logger, error_type="print_failed")
        self.remove_from_queue(order_id)
        self.alert(
            f"Sprawdz etykiete zamowienia {order_data.get('customer') or order_id}",
            f"{reason}.\nJesli etykiety nie ma, wydrukuj ja ponownie z historii drukowania "
            f"({order_id}).",
        )


__all__ = ["IN_PROGRESS_TIMEOUT", "PrintQueueProcessor"]
