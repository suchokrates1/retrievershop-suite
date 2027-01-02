"""Male wartosci trwale miedzy restartami i workerami (tabela ``agent_state``).

Funkcje biora polaczenie albo sesje, wiec zapis moze wejsc do transakcji
wywolujacego.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import text


def read_state(conn, key: str) -> Optional[str]:
    row = conn.execute(
        text("SELECT value FROM agent_state WHERE key = :k"), {"k": key}
    ).fetchone()
    return row[0] if row else None


def write_state(conn, key: str, value: Optional[str]) -> None:
    """Zapisz wartosc. ``None`` usuwa klucz."""
    if value is None:
        conn.execute(text("DELETE FROM agent_state WHERE key = :k"), {"k": key})
        return
    conn.execute(
        text(
            "INSERT INTO agent_state(key, value) VALUES (:k, :v) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        ),
        {"k": key, "v": value},
    )


__all__ = ["read_state", "write_state"]
