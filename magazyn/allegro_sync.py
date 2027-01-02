from datetime import datetime, timezone
import logging
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from collections.abc import Mapping

from requests.exceptions import HTTPError

from . import allegro_api
from .models.allegro import AllegroOffer
from .models.products import Product, ProductSize
from .db import get_session
from .parsing import parse_offer_title, normalize_color
from .services.offer_catalog import refresh_offers_catalog
from .services.order_sync import match_product_to_warehouse
from .metrics import ALLEGRO_SYNC_ERRORS_TOTAL
from .domain import allegro_prices
from .domain.allegro_offer_upsert import upsert_offer_from_api
from .settings_store import SettingsPersistenceError

logger = logging.getLogger(__name__)


_COLOR_COMPONENT_PATTERN = re.compile(r"[\s/\-]+")


def _normalize_color_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    stripped = "".join(char for char in normalized if not unicodedata.combining(char))
    return stripped.casefold().strip()


def _normalized_product_color_components(value: str) -> set[str]:
    components: set[str] = set()
    for component in _COLOR_COMPONENT_PATTERN.split(value or ""):
        component = component.strip()
        if not component:
            continue
        normalized_component = normalize_color(component)
        key = _normalize_color_key(normalized_component)
        if key:
            components.add(key)
    return components


PAGE_SIZE = 100


def _failure(reason: str, message: str) -> RuntimeError:
    ALLEGRO_SYNC_ERRORS_TOTAL.labels(reason=reason).inc()
    logger.error(message, exc_info=True)
    return RuntimeError(message)


def _fetch_page(token: str, offset: int) -> Mapping:
    try:
        data = allegro_api.fetch_offers(token, offset=offset, limit=PAGE_SIZE)
    except HTTPError as exc:
        status_code = getattr(exc.response, "status_code", None)
        message = f"Failed to fetch Allegro offers at offset {offset}: HTTP status {status_code}"
        if status_code == 401:
            message += "; please re-authorize the Allegro integration"
        raise _failure("http", message) from exc
    except Exception as exc:
        raise _failure("unexpected", f"Failed to fetch Allegro offers at offset {offset}") from exc
    if not isinstance(data, Mapping):
        raise _failure(
            "unexpected",
            f"Failed to fetch Allegro offers at offset {offset}: malformed response from Allegro",
        )
    return data


def _fetch_all_offers() -> tuple[list[dict], bool]:
    """Oferty konta i informacja, czy lista jest pelna.

    Odpowiedz nie ma linku do nastepnej strony, tylko liczbe wszystkich ofert.
    """
    try:
        token = allegro_api.current_access_token()
    except SettingsPersistenceError as exc:
        raise _failure(
            "settings_store",
            "Cannot save the Allegro token because the settings store is read-only",
        ) from exc
    except RuntimeError as exc:
        raise _failure(
            "token_refresh", "Missing Allegro token; please re-authorize the Allegro integration"
        ) from exc

    offers: list[dict] = []
    offset = 0
    while True:
        data = _fetch_page(token, offset)
        page = data.get("offers") or data.get("items", {}).get("offers", [])
        offers += page
        complete = len(offers) >= data.get("totalCount", 0)
        if complete or not page:
            return offers, complete
        offset += PAGE_SIZE


def _offer_price(offer: dict) -> Decimal | None:
    """Cena oferty, zero bez ceny, ``None`` dla wartosci, ktorej nie da sie odczytac."""
    amount = offer.get("price")
    if amount is None:
        selling_mode = offer.get("sellingMode")
        price = selling_mode.get("price") if isinstance(selling_mode, Mapping) else None
        amount = price.get("amount") if isinstance(price, Mapping) else None
    if amount is None:
        return Decimal("0.00")
    try:
        return Decimal(amount).quantize(Decimal("0.01"))
    except (TypeError, ValueError, InvalidOperation):
        logger.error("Invalid price data for offer %s: %r", offer.get("id"), amount)
        return None


def _size_from_title(session, title: str) -> ProductSize | None:
    """Rozmiar podpowiedziany przez tytul. Kod EAN ma pierwszenstwo i dochodzi pozniej."""
    name, color, size = parse_offer_title(title)
    sizes = (
        session.query(ProductSize)
        .join(Product)
        .filter(Product.name == name, ProductSize.size == size)
        .all()
    )
    color_key = _normalize_color_key(normalize_color(color))
    if not color_key:
        found = next((ps for ps in sizes if not ps.product.color), None)
    else:
        found = next(
            (
                ps for ps in sizes
                if _normalize_color_key(normalize_color(ps.product.color or "")) == color_key
            ),
            None,
        ) or next(
            (
                ps for ps in sizes
                if color_key in _normalized_product_color_components(ps.product.color or "")
            ),
            None,
        )
    if found or not (name and size):
        return found
    return match_product_to_warehouse(session, name, color or "", size)


def _save_offer(session, offer: dict) -> ProductSize | None:
    """Zapisz oferte i zwroc rozmiar, na ktory wskazuje jej tytul."""
    title = offer.get("name") or offer.get("title", "")
    product_size = _size_from_title(session, title) if title else None
    upsert_offer_from_api(
        session,
        offer_id=offer.get("id"),
        title=title,
        price=_offer_price(offer),
        offer_ean=None,
        publication_status=offer.get("publication", {}).get("status", "ACTIVE"),
        product_id=product_size.product_id if product_size else None,
        product_size_id=product_size.id if product_size else None,
        product_size=product_size,
        timestamp_dt=datetime.now(timezone.utc),
    )
    return product_size


def _end_missing_offers(session, present_ids: set[str]) -> None:
    """Lista z API zawiera tez wstrzymane oferty, wiec brakujaca zostala usunieta."""
    if not present_ids:
        return
    missing = session.query(AllegroOffer).filter(
        AllegroOffer.publication_status.in_(("ACTIVE", "INACTIVE")),
        ~AllegroOffer.offer_id.in_(present_ids),
    ).all()
    for offer in missing:
        offer.publication_status = "ENDED"
    if missing:
        logger.info("Oznaczono %d ofert jako ENDED (brak w API)", len(missing))


def sync_offers() -> dict:
    """Pobierz oferty z Allegro i zapisz je z podpowiedzia powiazania z magazynem.

    Zwraca ``fetched`` (pobrane), ``matched`` (rozpoznane po tytule)
    i ``trend_report`` (zmiany cen z historii).
    """
    offers, complete = _fetch_all_offers()
    matched_count = 0
    with get_session() as session:
        for offer in offers:
            if _offer_price(offer) is not None and _save_offer(session, offer):
                matched_count += 1
        if complete:
            _end_missing_offers(session, {offer.get("id") for offer in offers})
        session.flush()
        trend_report = allegro_prices.generate_trend_report(session)

    try:
        catalog_stats = refresh_offers_catalog()
        logger.info("Kody ofert z katalogu Allegro: %s", catalog_stats)
    except Exception:
        logger.exception("Nie odswiezono kodow ofert z katalogu Allegro")

    if trend_report:
        logger.info("Generated Allegro price trend report with %d entries", len(trend_report))

    return {"fetched": len(offers), "matched": matched_count, "trend_report": trend_report}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sync_offers()
