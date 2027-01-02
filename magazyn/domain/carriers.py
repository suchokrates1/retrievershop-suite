"""Przewoznicy: id w Allegro API na podstawie nazwy przewoznika lub dostawy."""

from __future__ import annotations

from typing import Optional

CARRIER_ALLEGRO = "ALLEGRO"
CARRIER_OTHER = "OTHER"

# Kolejnosc ma znaczenie: "Allegro Kurier DPD" to DPD, a samo "Allegro" jest
# na koncu i lapie tylko dostawy wlasne (One Box, One Punkt, One Kurier).
_CARRIER_KEYWORDS = (
    ("inpost", "INPOST"),
    ("paczkomat", "INPOST"),
    ("dpd", "DPD"),
    ("dhl", "DHL"),
    ("ups", "UPS"),
    ("gls", "GLS"),
    ("fedex", "FEDEX"),
    ("poczta", "POCZTA_POLSKA"),
    ("pocztex", "POCZTA_POLSKA"),
    ("orlen", "ORLEN_PACZKA"),
    ("allegro", CARRIER_ALLEGRO),
)


def carrier_from_name(name: Optional[str], default: str = CARRIER_OTHER) -> Optional[str]:
    """Id przewoznika. ``None`` bez nazwy, ``default`` dla nieznanej."""
    if not name:
        return None
    lowered = name.lower()
    for keyword, carrier_id in _CARRIER_KEYWORDS:
        if keyword in lowered:
            return carrier_id
    return default


__all__ = ["CARRIER_ALLEGRO", "CARRIER_OTHER", "carrier_from_name"]
