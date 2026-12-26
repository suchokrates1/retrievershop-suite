#!/usr/bin/env python3
"""Potwierdz istniejace powiazania ofert zgodne z kodem EAN.

Domyslnie dziala na probe: liczy wszystko w transakcji i ja wycofuje.
Potwierdza tylko oferty, w ktorych obecne powiazanie i kod z katalogu wskazuja
ten sam rozmiar, a kodu nie uzywa oferta z innym rozmiarem. Reszte wypisuje do
recznego potwierdzenia. Ofert na Allegro nie zmienia.

    python -m magazyn.scripts.confirm_offer_mappings                 # proba
    python -m magazyn.scripts.confirm_offer_mappings --apply         # zapis

Kody pobiera z Allegro (sam odczyt) albo z pliku JSON ``--catalog-file``
o postaci ``{offer_id: odpowiedz GET /sale/product-offers/{offerId}}``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

from magazyn.domain import offer_mapping
from magazyn.models.allegro import AllegroOffer
from magazyn.models.products import ProductSize
from magazyn.services.offer_catalog import (
    CatalogData,
    extract_catalog_data,
    fetch_offer_catalog,
    save_catalog_data,
)

CatalogLoader = Callable[[str], Optional[CatalogData]]


def file_loader(path: Path) -> CatalogLoader:
    payload = json.loads(path.read_text(encoding="utf-8"))

    def load(offer_id: str) -> Optional[CatalogData]:
        details = payload.get(str(offer_id))
        if not details or details.get("error"):
            return None
        return extract_catalog_data(details)

    return load


def run(db, load_catalog: CatalogLoader) -> list[dict]:
    """Zapisz kody i potwierdz zgodne oferty w sesji ``db``. Bez commitu."""
    offers = (
        db.query(AllegroOffer)
        .filter(AllegroOffer.publication_status != "ENDED")
        .order_by(AllegroOffer.title, AllegroOffer.offer_id)
        .all()
    )
    missing_catalog = set()
    for offer in offers:
        data = load_catalog(offer.offer_id)
        if data is None:
            missing_catalog.add(offer.offer_id)
        else:
            save_catalog_data(db, offer, data)

    # Oceny przed zapisem, zeby kolejnosc ofert nie zmieniala wyniku.
    verdicts = [(offer, offer_mapping.evaluate_offer(db, offer)) for offer in offers]
    report = []
    for offer, verdict in verdicts:
        already = offer_mapping.is_confirmed(offer)
        # Powiazanie wpisane z samego kodu nie jest drugim, niezaleznym sygnalem.
        independent = offer.mapping_source != offer_mapping.SOURCE_EAN
        if not already and independent and verdict.status == offer_mapping.STATUS_AGREE:
            offer_mapping.set_mapping(
                offer, verdict.code_size, source=offer_mapping.SOURCE_EAN, confirmed=True
            )
            status = "confirmed"
        else:
            status = "already_confirmed" if already else verdict.status
        linked = db.get(ProductSize, offer.product_size_id) if offer.product_size_id else None
        report.append(
            {
                "offer_id": offer.offer_id,
                "title": offer.title,
                "paused": offer.publication_status == "INACTIVE",
                "ean": offer.ean,
                "status": status,
                "reason": "Nie pobrano danych z Allegro."
                if offer.offer_id in missing_catalog
                else verdict.reason,
                "linked": offer_mapping.size_label(linked) or "-",
            }
        )
    db.flush()
    return report


def print_report(report: list[dict], *, applied: bool) -> None:
    counts = Counter(row["status"] for row in report)
    print("ZAPISANO" if applied else "PROBA - nic nie zapisano")
    paused = sum(row["paused"] for row in report)
    print(f"Oferty: {len(report)} (w tym wstrzymane: {paused})")
    print(f"Potwierdzone automatycznie: {counts['confirmed']}")
    print(f"Potwierdzone wczesniej: {counts['already_confirmed']}")
    pending = [row for row in report if row["status"] not in ("confirmed", "already_confirmed")]
    selling = sum(not row["paused"] for row in pending)
    print(f"Do recznego potwierdzenia: {selling}, oraz wstrzymane: {len(pending) - selling}")
    for row in sorted(pending, key=lambda row: (row["paused"], row["status"], row["title"] or "")):
        print(f"\n[{row['status']}] {row['offer_id']}  {row['title']}{' (wstrzymana)' if row['paused'] else ''}")
        print(f"    EAN: {row['ean'] or '-'} | obecnie: {row['linked']}")
        print(f"    {row['reason']}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Potwierdzanie powiazan ofert zgodnych z EAN")
    parser.add_argument("--apply", action="store_true", help="zapisz zmiany (domyslnie proba)")
    parser.add_argument("--catalog-file", type=Path, help="kody z pliku JSON zamiast z Allegro")
    parser.add_argument("--db", help="sciezka bazy SQLite, gdy nie ustawiono DATABASE_URL")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    from magazyn import db as db_module
    from magazyn.config import settings

    db_module.configure_engine(args.db or settings.DB_PATH)
    loader = file_loader(args.catalog_file) if args.catalog_file else fetch_offer_catalog
    session = db_module.SessionLocal()
    try:
        report = run(session, loader)
        if args.apply:
            session.commit()
        else:
            session.rollback()
    finally:
        session.close()
    print_report(report, applied=args.apply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
