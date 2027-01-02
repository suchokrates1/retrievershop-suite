"""Oferty Allegro: lista, szczegoly, cena i nazwa."""

import logging
from decimal import Decimal
from typing import Optional

from requests.exceptions import HTTPError

from .client import allegro_request
from .core import _extract_allegro_error_details

logger = logging.getLogger(__name__)


def fetch_offers(access_token: str, offset: int = 0, limit: int = 100, **kwargs) -> dict:
    """Jedna strona ofert sprzedawcy (``GET /sale/offers``)."""
    return allegro_request(
        "GET", "/sale/offers",
        endpoint="offers",
        token=access_token,
        params={"offset": offset, "limit": limit, **kwargs},
    ).json()


def _failure(exc: Exception) -> dict:
    """Wynik nieudanego zadania z komunikatem Allegro, gdy jest."""
    if not isinstance(exc, HTTPError):
        return {"success": False, "error": str(exc)}
    details = _extract_allegro_error_details(exc.response)
    return {
        "success": False,
        "error": details.get("error_message") or str(exc),
        "details": details,
    }


def get_offer_details(offer_id: str) -> dict:
    """Szczegoly oferty z aktualna cena: ``success`` oraz dane albo ``error``."""
    try:
        data = allegro_request(
            "GET", f"/sale/product-offers/{offer_id}", endpoint="get-offer"
        ).json()
        price = ((data.get("sellingMode") or {}).get("price") or {})
        amount = price.get("amount")
        return {
            "success": True,
            "price": None if amount is None else Decimal(str(amount)),
            "currency": price.get("currency", "PLN"),
            "title": data.get("name"),
            "status": data.get("publication", {}).get("status"),
            "data": data,
        }
    except Exception as exc:
        return _failure(exc)


def get_offer_price(offer_id: str) -> dict:
    """Aktualna cena oferty: ``success``, ``price``, ``currency`` albo ``error``."""
    details = get_offer_details(offer_id)
    if not details["success"]:
        return {"success": False, "error": details["error"]}
    if details["price"] is None:
        return {"success": False, "error": "Brak ceny w odpowiedzi API"}
    return {"success": True, "price": details["price"], "currency": details["currency"]}


def get_offer_badge_price(offer_id: str) -> Optional[Decimal]:
    """Cena promocyjna z aktywnej kampanii (np. Allegro Days) albo ``None``."""
    try:
        data = allegro_request(
            "GET", "/sale/badges",
            endpoint="get-badge-price",
            params={"marketplace.id": "allegro-pl", "offer.id": offer_id},
        ).json()
        for badge in data.get("badges", []):
            if badge.get("process", {}).get("status") != "ACTIVE":
                continue
            amount = badge.get("prices", {}).get("bargain", {}).get("amount")
            if amount is not None:
                logger.info(
                    "Oferta %s w kampanii '%s': cena bargain=%s",
                    offer_id, badge.get("campaign", {}).get("name", "?"), amount,
                )
                return Decimal(str(amount))
        return None
    except Exception as exc:
        logger.warning("Blad pobierania badge dla oferty %s: %s", offer_id, exc)
        return None


def _patch_offer(offer_id: str, endpoint: str, payload: dict) -> dict:
    try:
        response = allegro_request(
            "PATCH", f"/sale/product-offers/{offer_id}", endpoint=endpoint, json=payload
        )
        return {"success": True, "data": response.json()}
    except Exception as exc:
        return _failure(exc)


def change_offer_name(offer_id: str, new_name: str) -> dict:
    """Zmien tytul oferty na Allegro."""
    return _patch_offer(offer_id, "change-name", {"name": new_name})


def change_offer_price(offer_id: str, new_price: Decimal) -> dict:
    """Zmien cene oferty na Allegro."""
    price = {"amount": str(new_price), "currency": "PLN"}
    return _patch_offer(offer_id, "change-price", {"sellingMode": {"price": price}})
