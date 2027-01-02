"""Uwierzytelnianie zadan sklepu: wspolny sekret w naglowku albo podpis tresci."""

from __future__ import annotations

import hashlib
import hmac

from flask import request

from ...settings_store import settings_store

_SECRET_KEYS = ("NEWSLETTER_MAIL_SECRET", "WOO_WEBHOOK_SECRET", "WOO_RETURN_WEBHOOK_SECRET")
_SIGNATURE_HEADERS = ("X-RS-Invoice-Signature", "X-RS-Mail-Signature")


def shop_request_authorized() -> bool:
    """Naglowek ``Authorization: Bearer <sekret>`` albo podpis HMAC-SHA256 tresci."""
    secret = next((value for key in _SECRET_KEYS if (value := settings_store.get(key))), "")
    if not secret:
        return False
    bearer = request.headers.get("Authorization", "")
    if bearer.startswith("Bearer ") and hmac.compare_digest(
        bearer[7:].strip().encode("utf-8"), secret.encode("utf-8")
    ):
        return True
    signature = next(
        (value for name in _SIGNATURE_HEADERS if (value := request.headers.get(name))), ""
    )
    digest = hmac.new(secret.encode("utf-8"), request.get_data(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(
        digest.encode(), signature.strip().removeprefix("sha256=").encode("utf-8")
    )
