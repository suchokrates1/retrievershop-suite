"""Warstwa odczytu i zapisu ustawien aplikacji w bazie danych."""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping, Optional

from sqlalchemy import text


APP_SETTINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


class SettingsDatabaseGateway:
    def __init__(self, *, logger, engine_factory) -> None:
        self._logger = logger
        self._engine_factory = engine_factory

    def load(self, db_path: Path) -> Optional[dict[str, str]]:
        """Wszystkie zapisane ustawienia. ``None``, gdy bazy nie da sie odczytac."""
        try:
            with self._connection(db_path) as conn:
                if conn is None:
                    return None
                rows = conn.execute(
                    text("SELECT key, value FROM app_settings ORDER BY key")
                ).fetchall()
        except Exception as exc:
            message = str(exc).lower()
            if "no such table" in message or "does not exist" in message:
                return {}
            self._logger.warning("Failed to read settings from database: %s", exc)
            return None
        return {row[0]: row[1] if row[1] is not None else "" for row in rows}

    def fetch_version(self, db_path: Path) -> Optional[str]:
        """Znacznik, ktory zmienia kazdy zapis i usuniecie. ``None``, gdy go brak."""
        try:
            with self._connection(db_path) as conn:
                if conn is None:
                    return None
                count, latest = conn.execute(
                    text("SELECT COUNT(*), MAX(updated_at) FROM app_settings")
                ).one()
        except Exception as exc:
            self._logger.debug("Failed to read app_settings version: %s", exc)
            return None
        return f"{count}:{latest}"

    def save(self, db_path: Path, changed: Mapping[str, str], removed: Iterable[str]) -> None:
        """Zapisz i usun klucze w jednej transakcji."""
        from ..db import db_connect, engine as configured_engine
        from ..settings_store import SettingsPersistenceError

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        written = [{"key": key, "value": value, "now": now} for key, value in changed.items()]
        deleted = [{"key": key} for key in removed]
        try:
            source = db_connect() if configured_engine is not None else self._connection(db_path)
            with source as conn:
                if conn is None:
                    raise RuntimeError("Database not configured")
                conn.execute(text(APP_SETTINGS_SCHEMA))
                if written:
                    conn.execute(
                        text("""
                            INSERT INTO app_settings(key, value, updated_at)
                            VALUES (:key, :value, :now)
                            ON CONFLICT(key) DO UPDATE SET
                                value = excluded.value,
                                updated_at = excluded.updated_at
                        """),
                        written,
                    )
                if deleted:
                    conn.execute(text("DELETE FROM app_settings WHERE key = :key"), deleted)
                conn.commit()
        except Exception as exc:
            self._logger.exception("Failed to persist settings to database")
            raise SettingsPersistenceError("Failed to persist settings to database") from exc

    @contextmanager
    def _connection(self, db_path: Path):
        """Polaczenie z baza aplikacji, a przed jej konfiguracja z tymczasowej."""
        from ..db import engine as configured_engine

        if configured_engine is not None and _same_database(configured_engine, db_path):
            with configured_engine.connect() as conn:
                yield conn
            return

        database_url = os.environ.get("DATABASE_URL", "")
        if not database_url.startswith("postgresql"):
            if not db_path.exists():
                yield None
                return
            database_url = f"sqlite:///{db_path}"
        engine = self._engine_factory(database_url, future=True)
        try:
            with engine.connect() as conn:
                yield conn
        finally:
            engine.dispose()


def _same_database(engine, db_path: Path) -> bool:
    """SQLite musi wskazywac ten sam plik. Inna baza jest zawsze ta wlasciwa."""
    database = engine.url.database
    if not engine.url.drivername.startswith("sqlite") or not database or database == ":memory:":
        return True
    return Path(database).resolve() == Path(db_path).resolve()


__all__ = ["APP_SETTINGS_SCHEMA", "SettingsDatabaseGateway"]
