"""Wystawienie dokumentu wFirma najwyzej raz.

Przed wyslaniem zapisujemy znacznik. Zostaje on tylko wtedy, gdy nie wiadomo,
czy wFirma utworzyla dokument (timeout, 5xx, restart). Nastepna proba najpierw
szuka wtedy dokumentu w wFirma.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable, Optional

from ..db import db_connect
from ..wfirma_api.client import WFirmaUncertainError
from .agent_state import read_state, write_state

logger = logging.getLogger(__name__)


def pending_key(order_id: str, kind: str) -> str:
    return f"wfirma_pending:{kind}:{order_id}"


def create_document_once(
    key: str,
    *,
    find: Callable[[], Optional[dict]],
    create: Callable[[], dict],
) -> dict:
    """Utworz dokument albo przejmij ten z poprzedniej, przerwanej proby.

    Po zapisaniu numeru dokumentu wywolujacy kasuje znacznik
    (``write_state(db, key, None)``) w tej samej transakcji.
    """
    with db_connect() as conn:
        unfinished = read_state(conn, key) is not None
    if unfinished:
        found = find()
        if found:
            logger.warning("Przejmuje dokument wFirma %s z przerwanej proby", found["invoice_number"])
            return found

    with db_connect() as conn:
        write_state(conn, key, datetime.now().isoformat(timespec="seconds"))
    try:
        return create()
    except WFirmaUncertainError:
        raise
    except Exception:
        with db_connect() as conn:
            write_state(conn, key, None)
        raise


__all__ = ["create_document_once", "pending_key"]
