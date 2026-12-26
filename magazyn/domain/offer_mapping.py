"""Powiazanie ofert i pozycji zamowien z rozmiarem w magazynie.

Kolejnosc przy pozycji zamowienia:

1. oferta z potwierdzonym powiazaniem (czlowiek albo zgodny kod),
2. nasza sygnatura w ``offer.external.id`` (``PS-<id rozmiaru>``),
3. kod EAN z katalogu Allegro, o ile nic mu nie przeczy.

Tytul oferty jest tylko podpowiedzia: moze wstrzymac dopasowanie po kodzie,
ale nigdy samodzielnie nie wskazuje rozmiaru, z ktorego schodzi stan.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import or_

from ..constants import UNIWERSALNY, normalize_size_token
from ..models.allegro import AllegroOffer
from ..models.orders import OrderProduct
from ..models.products import ProductSize, Sale
from ..parsing import parse_product_info
from .product_codes import clean_code, find_size_by_code

logger = logging.getLogger(__name__)

# Zrodla powiazania oferty (``AllegroOffer.mapping_source``).
SOURCE_MANUAL = "manual"
SOURCE_EAN = "ean"
SOURCE_TITLE = "title"

# Zrodla dopasowania pozycji (``OrderProduct.match_source``).
MATCH_OFFER = "offer"
MATCH_EXTERNAL = "external"
MATCH_EAN = "ean"
MATCH_CODE = "code"
MATCH_MANUAL = "manual"
MATCH_UNRESOLVED = "unresolved"
MATCH_REVIEWED = "reviewed"
TRUSTED_MATCHES = frozenset(
    {MATCH_OFFER, MATCH_EXTERNAL, MATCH_EAN, MATCH_CODE, MATCH_MANUAL}
)

STATUS_AGREE = "agree"
STATUS_CODE_ONLY = "code_only"
STATUS_CONFLICT = "conflict"
STATUS_UNLINKED = "unlinked"
STATUS_UNCONFIRMED = "unconfirmed"

_EXTERNAL_ID = re.compile(r"^PS-(\d+)$", re.IGNORECASE)


@dataclass(frozen=True)
class OfferVerdict:
    """Co kod z katalogu mowi o powiazaniu oferty."""

    status: str
    reason: str
    code_size: Optional[ProductSize] = None

    @property
    def code_is_safe(self) -> bool:
        return self.status in (STATUS_AGREE, STATUS_CODE_ONLY)


@dataclass(frozen=True)
class ItemMatch:
    """Wynik dopasowania pozycji zamowienia."""

    product_size: Optional[ProductSize]
    source: str
    reason: str = ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def size_label(product_size: Optional[ProductSize]) -> str:
    if product_size is None:
        return ""
    product = product_size.product
    parts = [product.name if product else "", (product.color if product else "") or "", product_size.size]
    return " ".join(part for part in parts if part)


def is_confirmed(offer: Optional[AllegroOffer]) -> bool:
    return bool(offer and offer.mapping_confirmed_at and offer.product_size_id)


def title_hint(db, title: str) -> Optional[ProductSize]:
    """Rozmiar odczytany z tytulu - wylacznie podpowiedz dla czlowieka."""
    from ..services.order_sync import match_product_to_warehouse

    name, size, color = parse_product_info({"name": title or ""})
    if not name or not size:
        return None
    return match_product_to_warehouse(db, name, color or "", size)


def _title_contradiction(db, title: str, product_size: ProductSize) -> str:
    _name, size, _color = parse_product_info({"name": title or ""})
    wanted = normalize_size_token(size) or size or ""
    actual = normalize_size_token(product_size.size) or product_size.size or ""
    if wanted and wanted != UNIWERSALNY and wanted.upper() != actual.upper():
        return f"tytuł mówi o rozmiarze {wanted}"
    hint = title_hint(db, title)
    if hint is not None and hint.id != product_size.id:
        return f"tytuł wskazuje: {size_label(hint)}"
    return ""


def offers_sharing_code(db, offer: AllegroOffer, linked_elsewhere_than: Optional[int]) -> list[AllegroOffer]:
    """Inne oferty z tym samym kodem, powiazane z innym rozmiarem niz podany.

    Zakonczone oferty licza sie tylko z potwierdzonym powiazaniem - ich stare
    powiazania pochodza z tytulow.
    """
    if not offer.ean:
        return []
    query = db.query(AllegroOffer).filter(
        AllegroOffer.ean == offer.ean,
        AllegroOffer.offer_id != offer.offer_id,
        AllegroOffer.product_size_id.isnot(None),
        or_(
            AllegroOffer.publication_status != "ENDED",
            AllegroOffer.mapping_confirmed_at.isnot(None),
        ),
    )
    if linked_elsewhere_than is not None:
        query = query.filter(AllegroOffer.product_size_id != linked_elsewhere_than)
    return query.order_by(AllegroOffer.offer_id).all()


def evaluate_offer(db, offer: AllegroOffer) -> OfferVerdict:
    """Porownaj kod z katalogu z powiazaniem, innymi ofertami i tytulem."""
    fallback = STATUS_UNCONFIRMED if offer.product_size_id else STATUS_UNLINKED
    code = clean_code(offer.ean)
    if not code:
        return OfferVerdict(fallback, "Brak kodu EAN z katalogu Allegro.")
    code_size = find_size_by_code(db, code)
    if code_size is None:
        return OfferVerdict(fallback, f"Kodu {code} nie ma w magazynie.")

    if offer.product_size_id and offer.product_size_id != code_size.id:
        return OfferVerdict(
            STATUS_CONFLICT, f"Kod {code} należy do: {size_label(code_size)}.", code_size
        )
    shared = offers_sharing_code(db, offer, code_size.id)
    if shared:
        return OfferVerdict(
            STATUS_CONFLICT,
            f"Ten sam kod {code} ma oferta {shared[0].offer_id} powiązana z innym rozmiarem.",
            code_size,
        )
    if offer.product_size_id == code_size.id:
        return OfferVerdict(STATUS_AGREE, "Powiązanie i kod są zgodne.", code_size)
    contradiction = _title_contradiction(db, offer.title or "", code_size)
    if contradiction:
        return OfferVerdict(
            STATUS_CONFLICT,
            f"Kod {code} należy do: {size_label(code_size)}, ale {contradiction}.",
            code_size,
        )
    return OfferVerdict(STATUS_CODE_ONLY, "Rozmiar wskazuje tylko kod.", code_size)


def set_mapping(
    offer: AllegroOffer,
    product_size: ProductSize,
    *,
    source: str,
    confirmed: bool,
) -> None:
    offer.product_size_id = product_size.id
    offer.product_id = product_size.product_id
    offer.mapping_source = source
    offer.mapping_confirmed_at = _now() if confirmed else None


def apply_code_mapping(db, offer: AllegroOffer) -> OfferVerdict:
    """Uzyj kodu z katalogu: potwierdz zgodne powiazanie albo uzupelnij brak.

    Potwierdzonych ofert nie rusza. Sam kod, bez drugiego sygnalu, wpisuje
    powiazanie niepotwierdzone.
    """
    verdict = evaluate_offer(db, offer)
    if is_confirmed(offer):
        return verdict
    if verdict.status == STATUS_AGREE:
        # Powiazanie wpisane wczesniej z samego kodu nie jest drugim sygnalem.
        if offer.mapping_source != SOURCE_EAN:
            set_mapping(offer, verdict.code_size, source=SOURCE_EAN, confirmed=True)
            db.flush()
    elif verdict.status == STATUS_CODE_ONLY:
        hint = title_hint(db, offer.title or "")
        set_mapping(
            offer,
            verdict.code_size,
            source=SOURCE_EAN,
            confirmed=hint is not None and hint.id == verdict.code_size.id,
        )
        db.flush()
    return verdict


def store_catalog_data(offer: AllegroOffer, *, product_id: Optional[str], ean: Optional[str]) -> None:
    """Zapisz dane z katalogu. Zmiana kodu uniewaznia potwierdzenie z kodu."""
    new_ean = clean_code(ean) or None
    if (
        offer.mapping_source == SOURCE_EAN
        and offer.mapping_confirmed_at
        and offer.ean
        and new_ean != offer.ean
    ):
        logger.warning(
            "Oferta %s zmienila kod %s -> %s, powiazanie wymaga ponownego potwierdzenia",
            offer.offer_id,
            offer.ean,
            new_ean,
        )
        offer.mapping_confirmed_at = None
        offer.mapping_source = SOURCE_TITLE
    offer.ean = new_ean
    offer.catalog_product_id = product_id
    offer.catalog_synced_at = _now()


def confirm_offer(db, offer: AllegroOffer, product_size: ProductSize) -> int:
    """Potwierdzenie przez czlowieka. Zwraca liczbe poprawionych pozycji.

    Pozycje zamowien, z ktorych stan jeszcze nie zszedl, dostaja nowy rozmiar
    od razu; rozliczone zostaja przy tym, z czego zeszla sztuka. Historycznych
    pozycji (bez ``match_source``) nie rusza - starsze sprzedaze nie maja
    numeru zamowienia, wiec nie widac, czy stan zszedl.
    """
    set_mapping(offer, product_size, source=SOURCE_MANUAL, confirmed=True)
    db.flush()
    sold_orders = db.query(Sale.order_id).filter(Sale.order_id.isnot(None))
    items = (
        db.query(OrderProduct)
        .filter(
            OrderProduct.auction_id == offer.offer_id,
            OrderProduct.match_source.isnot(None),
            OrderProduct.match_source != MATCH_MANUAL,
            OrderProduct.order_id.notin_(sold_orders),
        )
        .all()
    )
    for item in items:
        item.product_size_id = product_size.id
        item.match_source = MATCH_OFFER
    db.flush()
    return len(items)


def clear_mapping(offer: AllegroOffer) -> None:
    offer.product_size_id = None
    offer.product_id = None
    offer.mapping_source = None
    offer.mapping_confirmed_at = None


def _match_external_id(db, external_id) -> Optional[ProductSize]:
    found = _EXTERNAL_ID.match(clean_code(external_id))
    return db.get(ProductSize, int(found.group(1))) if found else None


def resolve_item(db, item: dict) -> ItemMatch:
    """Dopasuj pozycje zamowienia do rozmiaru. Nigdy po samym tytule."""
    offer_id = clean_code(item.get("auction_id"))
    if not offer_id:
        return _resolve_by_own_code(db, item)

    offer = db.query(AllegroOffer).filter(AllegroOffer.offer_id == offer_id).first()
    if is_confirmed(offer):
        product_size = db.get(ProductSize, offer.product_size_id)
        if product_size is not None:
            return ItemMatch(product_size, MATCH_OFFER)

    product_size = _match_external_id(db, item.get("sku"))
    if product_size is not None:
        return ItemMatch(product_size, MATCH_EXTERNAL)

    if offer is None:
        return ItemMatch(None, MATCH_UNRESOLVED, f"Nieznana oferta {offer_id}.")
    verdict = evaluate_offer(db, offer)
    if verdict.code_is_safe:
        return ItemMatch(verdict.code_size, MATCH_EAN)
    return ItemMatch(None, MATCH_UNRESOLVED, verdict.reason)


def _resolve_by_own_code(db, item: dict) -> ItemMatch:
    """Sklep Woo i zamowienia reczne: kod podany przy pozycji."""
    for key in ("ean", "barcode", "sku"):
        product_size = find_size_by_code(db, item.get(key))
        if product_size is not None:
            return ItemMatch(product_size, MATCH_CODE)
    product_size = _match_external_id(db, item.get("sku"))
    if product_size is not None:
        return ItemMatch(product_size, MATCH_EXTERNAL)
    return ItemMatch(None, MATCH_UNRESOLVED, "Pozycja nie ma znanego kodu.")


__all__ = [
    "ItemMatch",
    "OfferVerdict",
    "apply_code_mapping",
    "clear_mapping",
    "confirm_offer",
    "evaluate_offer",
    "is_confirmed",
    "offers_sharing_code",
    "resolve_item",
    "set_mapping",
    "size_label",
    "store_catalog_data",
    "title_hint",
]
