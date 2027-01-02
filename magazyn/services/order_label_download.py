"""Przygotowanie etykiety zamowienia do pobrania."""

from __future__ import annotations

import base64
import tempfile
from dataclasses import dataclass

from .order_labels import fetch_order_labels


@dataclass(frozen=True)
class PreparedOrderLabel:
    path: str
    filename: str
    mimetype: str


def prepare_order_label_download(order_id: str, label_agent) -> PreparedOrderLabel | None:
    """Pobierz pierwsza dostepna etykiete zamowienia i zapisz ja do pliku tymczasowego."""
    for label_data, extension in fetch_order_labels(order_id, label_agent):
        label_bytes = base64.b64decode(label_data)
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=f".{extension}")
        temp_file.write(label_bytes)
        temp_file.close()
        return PreparedOrderLabel(
            path=temp_file.name,
            filename=f"etykieta_{order_id}.{extension}",
            mimetype="application/pdf" if extension == "pdf" else "application/octet-stream",
        )
    return None


__all__ = ["PreparedOrderLabel", "prepare_order_label_download"]