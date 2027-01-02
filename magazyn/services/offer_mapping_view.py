"""Dane i operacje ekranu potwierdzania ofert."""

from __future__ import annotations

import re
from typing import Optional

from ..allegro_helpers import build_inventory_list
from ..domain import offer_mapping
from ..domain.product_codes import add_code, clean_code, find_size_by_code
from ..models.allegro import AllegroOffer
from ..models.orders import Order, OrderProduct
from ..models.products import ProductSize, Sale
from ..domain.order_status_query import latest_statuses_map

STATUS_ORDER = (
    offer_mapping.STATUS_CONFLICT,
    offer_mapping.STATUS_UNLINKED,
    offer_mapping.STATUS_UNCONFIRMED,
)
STATUS_LABELS = {
    offer_mapping.STATUS_CONFLICT: "Sprzeczne",
    offer_mapping.STATUS_UNLINKED: "Bez powiązania",
    offer_mapping.STATUS_UNCONFIRMED: "Niepotwierdzone",
}
FILTER_PAUSED = "paused"
CLOSED_ORDER_STATUSES = frozenset({"anulowano"})


def screen_status(offer: AllegroOffer, verdict: offer_mapping.OfferVerdict) -> str:
    """Zgodny kod bez zapisanego potwierdzenia to nadal oferta do potwierdzenia."""
    if verdict.code_is_safe:
        return (
            offer_mapping.STATUS_UNCONFIRMED
            if offer.product_size_id
            else offer_mapping.STATUS_UNLINKED
        )
    return verdict.status


def _suggestions(db, offer: AllegroOffer, verdict: offer_mapping.OfferVerdict) -> list[dict]:
    """Kandydaci do potwierdzenia; ten sam rozmiar laczy zrodla w jeden wpis."""
    linked = db.get(ProductSize, offer.product_size_id) if offer.product_size_id else None
    candidates = (
        ("obecne powiązanie", linked),
        ("kod EAN", verdict.code_size),
        ("tytuł", offer_mapping.title_hint(db, offer.title or "")),
    )
    result: dict[int, dict] = {}
    for origin, product_size in candidates:
        if product_size is None:
            continue
        entry = result.setdefault(
            product_size.id,
            {"id": product_size.id, "label": offer_mapping.size_label(product_size), "origins": []},
        )
        entry["origins"].append(origin)
    return list(result.values())


def can_learn_code(db, offer: AllegroOffer, size_id: Optional[int]) -> bool:
    """Obcy kod mozna dopisac, gdy inne oferty z nim sprzedaja ten sam rozmiar."""
    code = clean_code(offer.ean)
    if not code or find_size_by_code(db, code) is not None:
        return False
    other = (
        db.query(AllegroOffer.id)
        .filter(
            AllegroOffer.ean == code,
            AllegroOffer.offer_id != offer.offer_id,
            AllegroOffer.publication_status != "ENDED",
            (AllegroOffer.product_size_id.is_(None)) | (AllegroOffer.product_size_id != size_id),
        )
        .first()
    )
    return other is None


def pending_offers(db) -> list[dict]:
    rows = (
        db.query(AllegroOffer)
        .filter(
            AllegroOffer.publication_status != "ENDED",
            (AllegroOffer.mapping_confirmed_at.is_(None))
            | (AllegroOffer.product_size_id.is_(None)),
        )
        .order_by(AllegroOffer.title, AllegroOffer.offer_id)
        .all()
    )
    result = []
    for offer in rows:
        verdict = offer_mapping.evaluate_offer(db, offer)
        result.append(
            {
                "offer_id": offer.offer_id,
                "title": offer.title,
                "ean": offer.ean,
                "paused": offer.publication_status == "INACTIVE",
                "status": screen_status(offer, verdict),
                "reason": verdict.reason,
                "suggestions": _suggestions(db, offer, verdict),
                "can_learn_code": can_learn_code(db, offer, offer.product_size_id),
            }
        )
    return result


def unresolved_items(db) -> list[dict]:
    """Pozycje zamowien bez pewnego rozmiaru, najnowsze na gorze."""
    rows = (
        db.query(OrderProduct, Order)
        .join(Order, Order.order_id == OrderProduct.order_id)
        .filter(OrderProduct.match_source == offer_mapping.MATCH_UNRESOLVED)
        .order_by(OrderProduct.id.desc())
        .limit(200)
        .all()
    )
    order_ids = [order.order_id for _item, order in rows]
    statuses = latest_statuses_map(db, order_ids)
    sold = {
        order_id
        for (order_id,) in db.query(Sale.order_id).filter(Sale.order_id.in_(order_ids)).distinct()
    }
    return [
        {
            "id": item.id,
            "order_id": order.order_id,
            "name": item.name,
            "quantity": item.quantity,
            "auction_id": item.auction_id,
            "shipped": order.order_id in sold,
        }
        for item, order in rows
        if statuses.get(order.order_id) not in CLOSED_ORDER_STATUSES
    ]


def build_context(db, status_filter: str) -> dict:
    pending = pending_offers(db)
    # Wstrzymane oferty niczego nie sprzedaja, wiec nie licza sie do pracy.
    paused = [offer for offer in pending if offer["paused"]]
    offers = [offer for offer in pending if not offer["paused"]]
    counts = {status: sum(o["status"] == status for o in offers) for status in STATUS_ORDER}
    if status_filter == FILTER_PAUSED:
        offers = paused
    elif status_filter in STATUS_ORDER:
        offers = [offer for offer in offers if offer["status"] == status_filter]
    else:
        status_filter = ""
        offers.sort(key=lambda offer: STATUS_ORDER.index(offer["status"]))
    return {
        "offers": offers,
        "counts": counts,
        "total": sum(counts.values()),
        "paused_count": len(paused),
        "status_filter": status_filter,
        "status_labels": STATUS_LABELS,
        "items": unresolved_items(db),
        "inventory": build_inventory_list(db),
    }


def parse_size_choice(value: Optional[str]) -> Optional[int]:
    """Wybor z listy ma postac ``123 | Szelki ...``; dopuszczalny jest sam numer."""
    found = re.match(r"^\s*(\d+)\s*(\||$)", value or "")
    return int(found.group(1)) if found else None


def confirm(db, offer: AllegroOffer, product_size: ProductSize, *, learn: bool) -> tuple[int, str]:
    """Potwierdz oferte, opcjonalnie dopisz jej kod. Zwraca (pozycje, uwaga)."""
    warning = ""
    allowed = learn and can_learn_code(db, offer, product_size.id)
    if learn and not allowed:
        warning = f"Kodu {offer.ean or '-'} nie dopisano: używa go inna oferta albo inny rozmiar."
    updated = offer_mapping.confirm_offer(db, offer, product_size)
    if allowed:
        try:
            add_code(db, product_size, offer.ean, source="allegro")
        except ValueError as exc:
            warning = f"Kodu nie dopisano: {exc}"
    return updated, warning


__all__ = [
    "build_context",
    "can_learn_code",
    "confirm",
    "parse_size_choice",
    "pending_offers",
    "unresolved_items",
]
