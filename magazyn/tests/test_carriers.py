"""Jedna mapa przewoznikow dla etykiet, sledzenia i zwrotow."""

import pytest

from magazyn.domain.carriers import CARRIER_ALLEGRO, carrier_from_name
from magazyn.services.print_agent_shipments import resolve_carrier_id


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Allegro Paczkomaty InPost 24/7", "INPOST"),
        ("inpost paczkomat", "INPOST"),
        ("ALLEGRO KURIER DPD", "DPD"),
        ("dhl express", "DHL"),
        ("Allegro Automat DHL BOX 24/7 (AD)", "DHL"),
        ("Allegro Kurier UPS", "UPS"),
        ("Allegro Kurier GLS", "GLS"),
        ("Allegro Kurier FedEx", "FEDEX"),
        ("Allegro Kurier Pocztex", "POCZTA_POLSKA"),
        ("Poczta Polska", "POCZTA_POLSKA"),
        ("Allegro Automat Orlen Paczka", "ORLEN_PACZKA"),
        ("Allegro One Box", "ALLEGRO"),
        ("Allegro One Punkt", "ALLEGRO"),
        ("Odbior osobisty", "OTHER"),
        ("", None),
        (None, None),
    ],
)
def test_przewoznik_z_nazwy(name, expected):
    assert carrier_from_name(name) == expected


def test_nieznany_przewoznik_wedlug_wywolujacego():
    assert carrier_from_name("nieznany", CARRIER_ALLEGRO) == "ALLEGRO"


def test_numer_orlenu_dodaje_allegro_a_nie_my():
    assert resolve_carrier_id("Allegro Automat Orlen Paczka") == "ALLEGRO"
    assert resolve_carrier_id("Allegro Kurier DPD") == "DPD"
