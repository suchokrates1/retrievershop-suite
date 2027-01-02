"""Administracyjne akcje raportow cenowych uzywane przez blueprint."""

from __future__ import annotations

from dataclasses import dataclass

from ..db import get_session
from ..models.price_reports import ExcludedSeller, PriceReport, PriceReportItem
from ..settings_store import settings_store
from .price_report_processing import (
    ACTIVE_REPORT_STATUSES,
    count_active_offers,
    count_checked_offers,
    request_report,
)


@dataclass(frozen=True)
class AdminActionResult:
    message: str
    category: str


def get_max_discount_percent() -> float:
    try:
        value = settings_store.get("PRICE_MAX_DISCOUNT_PERCENT", "5")
        return float(value)
    except (ValueError, TypeError):
        return 5.0


def update_max_discount(max_discount: str) -> AdminActionResult:
    settings_store.update({"PRICE_MAX_DISCOUNT_PERCENT": max_discount})
    return AdminActionResult("Zapisano ustawienia", "success")


def list_excluded_sellers() -> list[ExcludedSeller]:
    with get_session() as session:
        return session.query(ExcludedSeller).order_by(ExcludedSeller.excluded_at.desc()).all()


def exclude_seller(seller_name_raw: str, reason_raw: str | None) -> AdminActionResult:
    seller_name = (seller_name_raw or "").strip()
    reason = (reason_raw or "").strip() or None

    if not seller_name:
        return AdminActionResult("Podaj nazwe sprzedawcy", "error")

    with get_session() as session:
        existing = session.query(ExcludedSeller).filter(
            ExcludedSeller.seller_name == seller_name
        ).first()

        if existing:
            return AdminActionResult(
                f"Sprzedawca '{seller_name}' juz jest wykluczony", "warning"
            )

        excluded = ExcludedSeller(seller_name=seller_name, reason=reason)
        session.add(excluded)
        session.commit()
        return AdminActionResult(f"Wykluczono sprzedawce '{seller_name}'", "success")


def remove_excluded_seller(seller_id: int) -> AdminActionResult:
    with get_session() as session:
        seller = session.query(ExcludedSeller).filter(ExcludedSeller.id == seller_id).first()

        if not seller:
            return AdminActionResult("Nie znaleziono sprzedawcy", "error")

        name = seller.seller_name
        session.delete(seller)
        session.commit()
        return AdminActionResult(f"Usunieto '{name}' z listy wykluczonych", "success")


def start_manual_report() -> AdminActionResult:
    """Zlec raport. Wykonuje go scheduler, ktory dziala w jednym workerze."""
    report_id, created = request_report()
    if not created:
        return AdminActionResult(f"Raport #{report_id} jest juz w toku", "warning")
    return AdminActionResult(f"Zlecono raport #{report_id}, ruszy w ciagu minuty", "success")


def resume_report(report_id: int) -> AdminActionResult:
    with get_session() as session:
        report = session.get(PriceReport, report_id)
        if report is None:
            return AdminActionResult("Nie znaleziono raportu do wznowienia", "error")
        if report.status not in ACTIVE_REPORT_STATUSES:
            report.status = "pending"
    return AdminActionResult(f"Wznowiono raport #{report_id}", "success")


def restart_report(report_id: int) -> AdminActionResult:
    """Sprawdz jeszcze raz oferty z bledami i te, ktorych raport nie objal."""
    with get_session() as session:
        report = session.get(PriceReport, report_id)
        if report is None:
            return AdminActionResult("Nie znaleziono raportu", "error")
        removed = (
            session.query(PriceReportItem)
            .filter(PriceReportItem.report_id == report_id, PriceReportItem.error.isnot(None))
            .delete(synchronize_session=False)
        )
        checked = count_checked_offers(session, report_id)
        report.items_checked = checked
        report.items_total = count_active_offers(session)
        remaining = max(0, report.items_total - checked)
        if report.status not in ACTIVE_REPORT_STATUSES:
            report.status = "pending"
    return AdminActionResult(
        f"Zrestartowano raport #{report_id}: {removed} bledow usunieto, "
        f"{remaining} do sprawdzenia",
        "success",
    )


__all__ = [
    "AdminActionResult",
    "exclude_seller",
    "get_max_discount_percent",
    "list_excluded_sellers",
    "remove_excluded_seller",
    "restart_report",
    "resume_report",
    "start_manual_report",
    "update_max_discount",
]