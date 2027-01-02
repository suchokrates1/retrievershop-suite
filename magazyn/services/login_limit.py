"""Limit nieudanych logowan wspolny dla wszystkich workerow (``agent_state``).

Liczymy osobno adres i nazwe uzytkownika. Limit na nazwe jest wyzszy, zeby
ktos z zewnatrz nie mogl latwo zablokowac pakujacych.
"""

from __future__ import annotations

import time

from flask import request
from sqlalchemy import text

WINDOW_SECONDS = 15 * 60
MAX_PER_ADDRESS = 10
MAX_PER_USER = 50


def _client_address() -> str:
    """Adres klienta. Ruch z internetu idzie przez Cloudflare, ktory podaje go w naglowku."""
    return request.headers.get("CF-Connecting-IP") or request.remote_addr or "?"


def _limits(username: str) -> dict[str, int]:
    prefix = f"login:{int(time.time() // WINDOW_SECONDS)}"
    return {
        f"{prefix}:ip:{_client_address()[:64]}": MAX_PER_ADDRESS,
        f"{prefix}:user:{username.strip().lower()[:64]}": MAX_PER_USER,
    }


def login_blocked(db, username: str) -> bool:
    return any(
        int(value or 0) >= limit
        for key, limit in _limits(username).items()
        for value in [
            db.execute(text("SELECT value FROM agent_state WHERE key = :k"), {"k": key}).scalar()
        ]
    )


def count_failed_login(db, username: str) -> None:
    """Dodaj probe jednym zapytaniem, wiec rownolegle workery nie gubia licznika."""
    keys = _limits(username)
    window = next(iter(keys)).split(":ip:")[0]
    db.execute(
        text("DELETE FROM agent_state WHERE key LIKE 'login:%' AND key NOT LIKE :current"),
        {"current": f"{window}:%"},
    )
    for key in keys:
        db.execute(
            text(
                "INSERT INTO agent_state(key, value) VALUES (:k, '1') ON CONFLICT(key) DO UPDATE "
                "SET value = CAST(CAST(agent_state.value AS INTEGER) + 1 AS TEXT)"
            ),
            {"k": key},
        )


__all__ = ["MAX_PER_ADDRESS", "MAX_PER_USER", "count_failed_login", "login_blocked"]
