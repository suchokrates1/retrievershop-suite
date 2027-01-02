"""Persistent settings service backed by the database."""

from __future__ import annotations

import logging
import os
import time
from collections import OrderedDict
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from typing import Iterable, Mapping, Optional

from sqlalchemy import create_engine

from . import settings_io
from .domain.settings_persistence import APP_SETTINGS_SCHEMA, SettingsDatabaseGateway

LOGGER = logging.getLogger(__name__)


class SettingsPersistenceError(RuntimeError):
    """Raised when settings cannot be persisted to any backing store."""


SCHEMA = APP_SETTINGS_SCHEMA

# Zmiana z innego workera jest widoczna najpozniej po tylu sekundach.
CHECK_INTERVAL_SECONDS = 3.0

def _default_db_path() -> Path:
    return Path(os.path.join(os.path.dirname(__file__), "database.db"))


class SettingsStore:
    """Store application configuration in the database."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._values: "OrderedDict[str, str]" = OrderedDict()
        self._namespace: Optional[SimpleNamespace] = None
        self._db_path: Path = _default_db_path()
        self._loaded = False
        self._db_version: Optional[str] = None
        self._checked_at = float("-inf")
        self._db_gateway = SettingsDatabaseGateway(
            logger=LOGGER,
            engine_factory=create_engine,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _resolve_db_path(self, source: Mapping[str, str]) -> Path:
        db_path = source.get("DB_PATH") or os.environ.get("DB_PATH")
        if not db_path:
            return _default_db_path()
        return Path(db_path)

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return

            self._read_all()
            self._loaded = True

    def _read_all(self) -> None:
        """Zloz wartosci od nowa: pliki .env, a na nich baza. Wymaga blokady."""
        env_values = settings_io.load_settings(
            include_hidden=True,
            example_path=settings_io.EXAMPLE_PATH,
            env_path=settings_io.ENV_PATH,
        )
        db_path = self._resolve_db_path(env_values)
        # Wersja przed wartosciami: zmiana pomiedzy nimi wywola jeszcze jeden
        # odczyt, zamiast zostac przeoczona.
        version = self._db_gateway.fetch_version(db_path)
        stored = self._db_gateway.load(db_path)
        self._checked_at = time.monotonic()
        if stored is None and self._loaded:
            return  # baza chwilowo niedostepna, zostaja ostatnie wartosci

        values = OrderedDict(env_values)
        values.update(stored or {})
        previous = self._values
        self._db_path = db_path
        self._values = OrderedDict(
            (key, "" if value is None else str(value)) for key, value in values.items()
        )
        self._namespace = self._build_namespace(self._values)
        self._apply_environment(self._values, previous.keys() - self._values.keys())
        self._db_version = version

    def _build_namespace(self, values: Mapping[str, str]) -> SimpleNamespace:
        processed_values = {}
        defaults = settings_io.load_settings(include_hidden=True)
        # Hardcoded fallbacks - overriding empty-string entries from .env.example
        # setdefault does NOT override existing empty-string values, so we use
        # explicit override: apply only when defaults[key] is empty or missing.
        _HARD_DEFAULTS = {
            "SENDER_NAME": "Alexandra Ka\u0142uga",
            "SENDER_COMPANY": "Retriever Shop",
            "SENDER_STREET": "Wroclawska 15/7",
            "SENDER_CITY": "Legnica",
            "SENDER_ZIPCODE": "59-220",
            "SENDER_EMAIL": "kontakt@retrievershop.pl",
            "SENDER_PHONE": "782865895",
            "CUPS_JOB_TIMEOUT_SECONDS": "120",
            "CUPS_JOB_POLL_INTERVAL_SECONDS": "2",
            "CUPS_PRINT_MAX_ATTEMPTS": "2",
        }
        for key, fallback in _HARD_DEFAULTS.items():
            if not defaults.get(key):  # override if missing OR empty string
                defaults[key] = fallback
        all_keys = set(values.keys()) | set(defaults.keys())

        for key in all_keys:
            value = values.get(key, defaults.get(key))
            if key.endswith('_AT') and value:
                try:
                    processed_values[key] = float(value)
                except (ValueError, TypeError):
                    processed_values[key] = value
            elif key.startswith('ENABLE_') or key.endswith('_ENABLED'):
                processed_values[key] = (value or "0") == "1"
            elif 'INTERVAL' in key or 'EXPIRY' in key or 'THRESHOLD' in key or 'PORT' in key or ('ID' in key and key != 'RECIPIENT_ID'):
                try:
                    processed_values[key] = int(value)
                except (ValueError, TypeError):
                        processed_values[key] = value
            else:
                processed_values[key] = value

        return SimpleNamespace(**processed_values)

    @staticmethod
    def _apply_environment(values: Mapping[str, str], removed: Iterable[str] = ()) -> None:
        for key in removed:
            os.environ.pop(key, None)
        for key, value in values.items():
            os.environ[key] = value

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @property
    def settings(self) -> SimpleNamespace:
        self._ensure_loaded()
        self._refresh_if_stale()
        if self._namespace is None:
            raise RuntimeError("Settings namespace is not loaded")
        return self._namespace

    def as_ordered_dict(
        self,
        *,
        include_hidden: bool = False,
        logger=None,
        on_error=None,
    ) -> "OrderedDict[str, str]":
        self._ensure_loaded()
        self._refresh_if_stale()
        ordered = settings_io.load_settings(
            include_hidden=include_hidden,
            logger=logger,
            on_error=on_error,
            example_path=settings_io.EXAMPLE_PATH,
            env_path=settings_io.ENV_PATH,
        )
        result: "OrderedDict[str, str]" = OrderedDict()

        for key in ordered.keys():
            if not include_hidden and key in settings_io.HIDDEN_KEYS:
                continue
            result[key] = self._values.get(key, ordered[key])

        for key, value in self._values.items():
            if key not in result and (
                include_hidden or key not in settings_io.HIDDEN_KEYS
            ):
                result[key] = value

        return result

    def update(self, values: Mapping[str, str]) -> None:
        self._ensure_loaded()
        # Porownanie ze stara kopia pominieloby zapis, ktory cofa zmiane z innego workera.
        self.refresh()
        self._refresh_if_stale()
        with self._lock:
            previous_values = OrderedDict(self._values)
            changed: OrderedDict[str, str] = OrderedDict()
            removed: list[str] = []
            for key, value in values.items():
                if value is None:
                    if key in self._values:
                        self._values.pop(key, None)
                        removed.append(key)
                    continue
                str_value = str(value)
                current = self._values.get(key)
                if current == str_value:
                    continue
                self._values[key] = str_value
                changed[key] = str_value

            if not changed and not removed:
                return

            try:
                self._db_gateway.save(self._db_path, changed, removed)
            except SettingsPersistenceError:
                self._values = previous_values
                self._namespace = self._build_namespace(self._values)
                raise

            self._apply_environment(changed, removed)
            self._namespace = self._build_namespace(self._values)
            # Nastepny odczyt sprawdzi baze, bo obok mogl zapisywac inny worker.
            self._checked_at = float("-inf")

    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Return a configuration value from the persistent store.

        Lookup order:
        1. Value explicitly saved to database (_values).
        2. Namespace default (from .env.example or hardcoded fallback).
        3. The ``default`` argument passed to this method.
        """

        self._ensure_loaded()
        self._refresh_if_stale()
        if key in self._values:
            return self._values[key]
        # Fall back to namespace default when the key was never persisted to DB.
        ns_val = getattr(self._namespace, key, None)
        if isinstance(ns_val, str) and ns_val:
            return ns_val
        return default

    def _refresh_if_stale(self) -> None:
        if time.monotonic() - self._checked_at < CHECK_INTERVAL_SECONDS:
            return
        with self._lock:
            if time.monotonic() - self._checked_at < CHECK_INTERVAL_SECONDS:
                return
            version = self._db_gateway.fetch_version(self._db_path)
            if version is None or version == self._db_version:
                self._checked_at = time.monotonic()
                return
            self._read_all()

    def refresh(self) -> None:
        """Sprawdz baze teraz, bez czekania na koniec ``CHECK_INTERVAL_SECONDS``."""
        self._checked_at = float("-inf")

    def reload(self) -> None:
        """Force reload settings from environment and database."""
        with self._lock:
            self._loaded = False
        self._ensure_loaded()


settings_store = SettingsStore()

__all__ = ["settings_store", "SettingsStore", "SettingsPersistenceError"]
