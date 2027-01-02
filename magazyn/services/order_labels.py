"""Operacje na etykietach wysylkowych zamowien."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..db import get_session
from . import label_agent_integrations as integrations
from .order_status import add_order_status
from .print_agent_errors import PrintOutcomeUnknown


@dataclass(frozen=True)
class LabelActionResult:
    message: str
    category: str
    printed: bool = False


def reprint_order_labels(order_id: str, label_agent: Any | None = None) -> LabelActionResult:
    """Wydrukuj etykiete od razu. Gdy czeka w kolejce agenta, zdejmij ja stamtad."""
    if label_agent is None:
        from .print_agent_runtime import agent as label_agent

    queued = [
        item for item in label_agent.storage.load_queue() if str(item.get("order_id")) == str(order_id)
    ]
    if queued:
        if not label_agent.storage.claim_queued_print(order_id):
            return LabelActionResult("Ta etykieta właśnie się drukuje", "warning")
        _print_queued(order_id, queued, label_agent)
    else:
        labels = list(fetch_order_labels(order_id, label_agent))
        if not labels:
            return LabelActionResult("Nie znaleziono etykiety do wydruku", "warning")
        for label_data, extension in labels:
            integrations.print_label(label_agent, label_data, extension, order_id)

    with get_session() as db:
        add_order_status(db, order_id, "wydrukowano", notes="Reprint etykiety")
    return LabelActionResult("Etykieta została wysłana do drukarki", "success", printed=True)


def _print_queued(order_id: str, queued: list[dict], label_agent: Any) -> None:
    storage = label_agent.storage
    try:
        for item in queued:
            integrations.print_label(label_agent, item["label_data"], item.get("ext") or "pdf", order_id)
    except PrintOutcomeUnknown:
        storage.remove_from_queue(order_id)
        raise
    except Exception:
        storage.return_to_queue(order_id, queued[0].get("retry_count") or 0)
        raise
    storage.remove_from_queue(order_id)


def fetch_order_labels(order_id: str, label_agent: Any) -> Iterator[tuple[str, str]]:
    """Etykiety istniejacych przesylek zamowienia jako (base64, rozszerzenie)."""
    for package in integrations.get_order_packages(label_agent, order_id):
        # InPost (sklep) oddaje gotowa etykiete razem z przesylka
        if package.get("label_pdf_b64"):
            yield package["label_pdf_b64"], package.get("label_ext") or "pdf"
            continue
        package_id = package.get("shipment_id") or package.get("package_id")
        if not package_id:
            continue
        courier_code = package.get("courier_code") or package.get("carrier_id") or ""
        label_data, extension = integrations.get_label(label_agent, courier_code, package_id)
        if label_data:
            yield label_data, extension


__all__ = ["LabelActionResult", "fetch_order_labels", "reprint_order_labels"]