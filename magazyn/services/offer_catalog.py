"""Kod EAN i produkt katalogowy ofert z Allegro (tylko odczyt)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import or_

from ..allegro_api.offers import get_offer_details
from ..db import get_session
from ..domain import offer_mapping
from ..domain.product_codes import clean_code, find_size_by_code
from ..models.allegro import AllegroOffer

logger = logging.getLogger(__name__)

EAN_PARAMETER_ID = "225693"
REFRESH_AFTER = timedelta(days=7)
RETRY_AFTER = timedelta(hours=6)


@dataclass(frozen=True)
class CatalogData:
    product_id: Optional[str]
    eans: tuple[str, ...]


def extract_catalog_data(details: dict) -> CatalogData:
    """Odczytaj produkt i kody z ``GET /sale/product-offers/{offerId}``.

    Zestaw kilku produktow albo kilka sztuk w ofercie nie ma jednego kodu.
    """
    product_set = details.get("productSet") or []
    if len(product_set) != 1:
        return CatalogData(None, ())
    entry = product_set[0]
    product = entry.get("product") or {}
    quantity = (entry.get("quantity") or {}).get("value", 1)
    if quantity not in (None, 1):
        return CatalogData(product.get("id"), ())
    eans: list[str] = []
    for parameter in product.get("parameters") or []:
        if (
            str(parameter.get("id")) != EAN_PARAMETER_ID
            and parameter.get("name") != "EAN (GTIN)"
        ):
            continue
        for value in parameter.get("values") or []:
            code = clean_code(value)
            if code and code not in eans:
                eans.append(code)
    return CatalogData(product.get("id"), tuple(eans))


def fetch_offer_catalog(offer_id: str) -> Optional[CatalogData]:
    """Pobierz dane katalogowe oferty. None, gdy Allegro nie odpowiedzialo."""
    details = get_offer_details(str(offer_id))
    if not details.get("success"):
        logger.warning("Brak danych katalogowych oferty %s: %s", offer_id, details.get("error"))
        return None
    return extract_catalog_data(details.get("data") or {})


def save_catalog_data(db, offer: AllegroOffer, data: CatalogData) -> None:
    """Zapisz dane; z kilku kodow wybierz ten, ktory znamy."""
    ean = next((code for code in data.eans if find_size_by_code(db, code)), None)
    if ean is None and data.eans:
        ean = data.eans[0]
    offer_mapping.store_catalog_data(offer, product_id=data.product_id, ean=ean)
    db.flush()


def _is_older_than(timestamp: Optional[str], age: timedelta) -> bool:
    if not timestamp:
        return True
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(timestamp) > age
    except (TypeError, ValueError):
        return True


def refresh_offers_catalog(*, sleep_s: float = 0.1) -> dict[str, int]:
    """Odswiez kody trwajacych ofert, potem ocen powiazania.

    Ocena idzie po pobraniu wszystkich kodow, bo ten sam kod przy dwoch
    ofertach z roznymi rozmiarami wyklucza automatyczne potwierdzenie.
    """
    stats = {"fetched": 0, "failed": 0, "confirmed": 0, "conflicts": 0}
    with get_session() as db:
        rows = (
            db.query(AllegroOffer.offer_id, AllegroOffer.catalog_synced_at)
            .filter(AllegroOffer.publication_status != "ENDED")
            .all()
        )
    for offer_id, synced_at in rows:
        if not _is_older_than(synced_at, REFRESH_AFTER):
            continue
        data = fetch_offer_catalog(offer_id)
        if data is None:
            stats["failed"] += 1
        else:
            with get_session() as db:
                offer = db.query(AllegroOffer).filter_by(offer_id=offer_id).first()
                if offer is not None:
                    save_catalog_data(db, offer, data)
                    stats["fetched"] += 1
        if sleep_s:
            time.sleep(sleep_s)

    with get_session() as db:
        offers = (
            db.query(AllegroOffer)
            .filter(
                AllegroOffer.publication_status != "ENDED",
                AllegroOffer.ean.isnot(None),
                or_(
                    AllegroOffer.mapping_confirmed_at.is_(None),
                    AllegroOffer.product_size_id.is_(None),
                ),
            )
            .order_by(AllegroOffer.offer_id)
            .all()
        )
        # Najpierw oceny, potem zapis - kolejnosc ofert nie moze zmieniac wyniku.
        verdicts = [(offer, offer_mapping.evaluate_offer(db, offer)) for offer in offers]
        for offer, verdict in verdicts:
            if verdict.code_is_safe:
                offer_mapping.apply_code_mapping(db, offer)
                if offer_mapping.is_confirmed(offer):
                    stats["confirmed"] += 1
            elif verdict.status == offer_mapping.STATUS_CONFLICT:
                stats["conflicts"] += 1
    return stats


def ensure_offer_known(db, offer_id, title: str, price) -> None:
    """Zadbaj, by oferta z zamowienia miala wiersz i kod z katalogu.

    Nowa oferta moze sie sprzedac przed dzienna synchronizacja. Nieudana proba
    jest zapamietana, zeby kazdy cykl zamowien nie pytal Allegro od nowa.
    """
    offer_id = clean_code(offer_id)
    if not offer_id:
        return
    offer = db.query(AllegroOffer).filter(AllegroOffer.offer_id == offer_id).first()
    if offer is None:
        offer = AllegroOffer(
            offer_id=offer_id,
            title=title or offer_id,
            price=price or 0,
            # Synchronizacja ofert ustawi status, jesli oferta nadal trwa.
            publication_status="UNKNOWN",
        )
        db.add(offer)
        db.flush()
    if offer_mapping.is_confirmed(offer) or offer.ean:
        return
    if not _is_older_than(offer.catalog_synced_at, RETRY_AFTER):
        return
    data = fetch_offer_catalog(offer_id)
    if data is None:
        offer.catalog_synced_at = datetime.now(timezone.utc).isoformat()
        db.flush()
        return
    save_catalog_data(db, offer, data)


__all__ = [
    "CatalogData",
    "ensure_offer_known",
    "extract_catalog_data",
    "fetch_offer_catalog",
    "refresh_offers_catalog",
    "save_catalog_data",
]
