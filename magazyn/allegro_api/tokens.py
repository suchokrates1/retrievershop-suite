"""Token Allegro: odczyt i odswiezanie w jednym miejscu dla calej aplikacji."""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Optional

from sqlalchemy import text

from . import auth
from .. import db
from ..env_tokens import update_allegro_tokens
from ..settings_store import SettingsPersistenceError, settings_store
from ..utils import parse_optional_int

logger = logging.getLogger(__name__)

# Dowolna stala liczba: wspolny klucz blokady doradczej w PostgreSQL.
_REFRESH_LOCK_KEY = 7_316_001
_REFRESH_LOCK_TIMEOUT = "60s"
_thread_lock = threading.Lock()


def current_access_token() -> str:
    """Zapisany token, a gdy go brak, nowy z tokenu odswiezania."""
    return settings_store.get("ALLEGRO_ACCESS_TOKEN") or renew_access_token(None)


def renew_access_token(rejected: Optional[str]) -> str:
    """Zwroc token inny niz ``rejected``.

    Token odswiezania dziala raz, wiec odswieza tylko jeden watek jednego
    workera. Pozostale czekaja i dostaja token, ktory on zapisal.
    """
    with _one_refresh_at_a_time():
        settings_store.refresh()
        stored = settings_store.get("ALLEGRO_ACCESS_TOKEN")
        if stored and stored != rejected:
            return stored

        refresh_token = settings_store.get("ALLEGRO_REFRESH_TOKEN")
        if not refresh_token:
            raise RuntimeError("Brak tokenu Allegro - wymagana autoryzacja")
        try:
            token_data = auth.refresh_token(refresh_token)
        except Exception as exc:
            raise RuntimeError(
                "Nie udalo sie odswiezyc tokenu Allegro - wymagana ponowna autoryzacja"
            ) from exc

        access_token = token_data.get("access_token")
        if not access_token:
            raise RuntimeError("Brak tokenu po odswiezeniu - wymagana ponowna autoryzacja")
        try:
            update_allegro_tokens(
                access_token,
                token_data.get("refresh_token") or refresh_token,
                parse_optional_int(token_data.get("expires_in")),
                {key: token_data[key] for key in ("scope", "token_type") if token_data.get(key)},
            )
        except SettingsPersistenceError:
            logger.exception("Nowy token Allegro nie zostal zapisany")
            raise
        return access_token


@contextmanager
def _one_refresh_at_a_time():
    with _thread_lock:
        if db.engine is None or db.engine.dialect.name != "postgresql":
            yield
            return
        with db.engine.begin() as conn:
            conn.execute(text(f"SET LOCAL lock_timeout = '{_REFRESH_LOCK_TIMEOUT}'"))
            conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _REFRESH_LOCK_KEY})
            yield


__all__ = ["current_access_token", "renew_access_token"]
