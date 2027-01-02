"""Zadania do API Allegro: token, naglowki, ponawianie i odswiezenie po 401."""

from __future__ import annotations

import logging
from typing import Optional

from requests import Response
from requests.exceptions import HTTPError

from .core import API_BASE_URL, _request_with_retry
from .tokens import current_access_token, renew_access_token

logger = logging.getLogger(__name__)

JSON_PUBLIC = "application/vnd.allegro.public.v1+json"
JSON_BETA = "application/vnd.allegro.beta.v1+json"


def allegro_request(
    method: str,
    path: str,
    *,
    endpoint: str,
    token: Optional[str] = None,
    accept: str = JSON_PUBLIC,
    content_type: Optional[str] = None,
    headers: Optional[dict] = None,
    **kwargs,
) -> Response:
    """Wykonaj zadanie i zwroc udana odpowiedz. Blad HTTP to ``HTTPError``.

    Odrzucony token (401) jest odswiezany raz, a zadanie powtarzane. 403 to brak
    uprawnien, wiec nowy token nic by nie zmienil. ``repeatable=True`` pozwala
    powtorzyc POST po urwanym polaczeniu (patrz ``_request_with_retry``).
    """
    access_token = token or current_access_token()
    if content_type is None and kwargs.get("json") is not None:
        content_type = accept if accept == JSON_BETA else JSON_PUBLIC

    def send() -> Response:
        request_headers = {"Accept": accept, **(headers or {})}
        request_headers["Authorization"] = f"Bearer {access_token}"
        if content_type:
            request_headers["Content-Type"] = content_type
        return _request_with_retry(
            method, f"{API_BASE_URL}{path}", endpoint=endpoint, headers=request_headers, **kwargs
        )

    try:
        return send()
    except HTTPError as exc:
        if getattr(exc.response, "status_code", None) != 401:
            raise
        try:
            access_token = renew_access_token(access_token)
        except RuntimeError as refresh_error:
            logger.error("Token Allegro odrzucony i nie odswiezony: %s", refresh_error)
            raise exc from refresh_error
    return send()


__all__ = ["JSON_BETA", "JSON_PUBLIC", "allegro_request"]
