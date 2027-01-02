"""Klient KSeF API 2.0. Tylko odczyt: token potrzebuje uprawnienia InvoiceRead.

Dokumentacja: https://github.com/CIRFMF/ksef-api
"""

from __future__ import annotations

import base64
import time
from datetime import datetime, timezone

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

API_URL = "https://api.ksef.mf.gov.pl/v2"
TIMEOUT = 15
LOGIN_WAIT_SECONDS = 15
_IN_PROGRESS, _SUCCESS = 100, 200


class KsefError(Exception):
    """Komunikat gotowy do pokazania na ekranie."""


class KsefClient:
    def __init__(self, token: str, nip: str):
        self._ksef_token = token
        self._nip = nip
        self._access_token: str | None = None

    @classmethod
    def from_settings(cls) -> "KsefClient":
        from ..settings_store import settings_store

        token = (settings_store.get("KSEF_TOKEN") or "").strip()
        nip = "".join(filter(str.isdigit, settings_store.get("KSEF_NIP") or ""))
        if not token or not nip:
            raise KsefError("Wpisz token KSeF i NIP firmy w ustawieniach.")
        return cls(token, nip)

    def purchase_invoices(self, seller_nip: str, since: datetime) -> list[dict]:
        """Metadane faktur sprzedawcy dla nas, bez korekt. Zakres do 100 dni."""
        result = self._request(
            "POST",
            "/invoices/query/metadata",
            token=self._login(),
            params={"sortOrder": "Desc", "pageSize": 250},
            json={
                "subjectType": "Subject2",
                "sellerNip": seller_nip,
                "invoiceTypes": ["Vat", "Roz", "Upr"],
                "dateRange": {
                    "dateType": "Issue",
                    "from": since.astimezone(timezone.utc).isoformat(timespec="seconds"),
                },
            },
        ).json()
        return result["invoices"]

    def invoice_xml(self, ksef_number: str) -> bytes:
        return self._request(
            "GET", f"/invoices/ksef/{ksef_number}", token=self._login()
        ).content

    def _login(self) -> str:
        if self._access_token:
            return self._access_token
        challenge = self._request("POST", "/auth/challenge").json()
        key_id, encrypted = self._encrypt(f"{self._ksef_token}|{challenge['timestampMs']}")
        started = self._request(
            "POST",
            "/auth/ksef-token",
            json={
                "challenge": challenge["challenge"],
                "contextIdentifier": {"type": "Nip", "value": self._nip},
                "encryptedToken": encrypted,
                "publicKeyId": key_id,
            },
        ).json()
        operation = started["authenticationToken"]["token"]
        self._wait_for_login(started["referenceNumber"], operation)
        tokens = self._request("POST", "/auth/token/redeem", token=operation).json()
        self._access_token = tokens["accessToken"]["token"]
        return self._access_token

    def _wait_for_login(self, reference: str, operation: str) -> None:
        deadline = time.monotonic() + LOGIN_WAIT_SECONDS
        while True:
            status = self._request("GET", f"/auth/{reference}", token=operation).json()["status"]
            if status["code"] == _SUCCESS:
                return
            if status["code"] != _IN_PROGRESS:
                reasons = [status.get("description"), *(status.get("details") or [])]
                raise KsefError("KSeF odrzucił logowanie: " + "; ".join(filter(None, reasons)))
            if time.monotonic() > deadline:
                raise KsefError("KSeF nie potwierdził logowania na czas. Spróbuj za chwilę.")
            time.sleep(1)

    def _encrypt(self, text: str) -> tuple[str, str]:
        """Identyfikator klucza KSeF i tekst zaszyfrowany tym kluczem."""
        now = datetime.now(timezone.utc)
        for item in self._request("GET", "/security/public-key-certificates").json():
            certificate = x509.load_der_x509_certificate(base64.b64decode(item["certificate"]))
            current = certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc
            if "KsefTokenEncryption" in item["usage"] and current:
                sha256 = hashes.SHA256()
                encrypted = certificate.public_key().encrypt(
                    text.encode(), padding.OAEP(padding.MGF1(sha256), sha256, None)
                )
                return item["publicKeyId"], base64.b64encode(encrypted).decode()
        raise KsefError("KSeF nie podał ważnego klucza do logowania.")

    def _request(self, method: str, path: str, *, token: str | None = None, **kwargs):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = requests.request(
                method, API_URL + path, headers=headers, timeout=TIMEOUT, **kwargs
            )
        except requests.RequestException as exc:
            raise KsefError("Brak połączenia z KSeF. Spróbuj za chwilę.") from exc
        if response.status_code == 429:
            seconds = response.headers.get("Retry-After", "")
            wait = f"za {int(seconds) // 60 + 1} min" if seconds.isdigit() else "później"
            raise KsefError(f"Limit zapytań do KSeF wyczerpany. Spróbuj {wait}.")
        if response.status_code in (401, 403):
            raise KsefError("KSeF odmówił dostępu. Sprawdź token i jego prawo do odczytu faktur.")
        if not response.ok:
            raise KsefError(f"KSeF zwrócił błąd {response.status_code}{_reason(response)}")
        return response


def _reason(response) -> str:
    """Opis bledu z odpowiedzi, jesli jest."""
    try:
        details = response.json()["exception"]["exceptionDetailList"]
        return ": " + "; ".join(item["exceptionDescription"] for item in details)
    except (ValueError, KeyError, TypeError):
        return "."


__all__ = ["KsefClient", "KsefError"]
