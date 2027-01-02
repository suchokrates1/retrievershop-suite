"""Zbieranie zamowien: co trafia na liste, skany, cofanie i ponowna synchronizacja."""

import re
import time
from datetime import datetime

import pytest

from magazyn.db import get_session
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.models.products import Product, ProductSize

BELT, LEASH, OTHER = "6900000000001", "6900000000002", "6900000000003"


@pytest.fixture
def sizes(app):
    with get_session() as db:
        result = {}
        for code, category, series, color, size in (
            (BELT, "Pas samochodowy", "Premium", "Czarny", "Uniwersalny"),
            (LEASH, "Smycz", "Active", "Granatowy", "M"),
            (OTHER, "Szelki", "Lumen", "Żółte", "L"),
        ):
            product = Product(category=category, series=series, color=color)
            product.sizes = [ProductSize(size=size, quantity=5, barcode=code)]
            db.add(product)
            db.flush()
            result[code] = product.sizes[0].id
        return result


def _order(order_id, items, *, status="wydrukowano", age_days=0, paid=100, cod=False):
    with get_session() as db:
        db.add(Order(
            order_id=order_id, platform="allegro", payment_done=paid, payment_method_cod=cod,
            date_add=int(time.time() - age_days * 86400),
        ))
        db.flush()
        for size_id, quantity in items:
            db.add(OrderProduct(
                order_id=order_id, name="Tytuł oferty", quantity=quantity, product_size_id=size_id,
            ))
        db.add(OrderStatusLog(order_id=order_id, status=status, timestamp=datetime.now()))


def _list(client):
    return [(i["name"], i["quantity"]) for i in client.get("/zbieranie/lista").get_json()["items"]]


def _scan(client, code):
    return client.post("/zbieranie/skan", json={"barcode": code}).get_json()


def test_lista_laczy_produkty_od_najstarszego_zamowienia(client, login, sizes):
    _order("nowe", [(sizes[LEASH], 1), (sizes[BELT], 1)])
    _order("stare", [(sizes[BELT], 2)], age_days=3)
    assert _list(client) == [("Pas czarny", 3), ("Smycz Active M granatowa", 1)]


@pytest.mark.parametrize(
    ("kwargs", "listed"),
    [
        ({"status": "pobrano"}, True),
        ({"status": "blad_druku"}, True),
        ({"status": "pobrano", "paid": 0}, False),
        ({"status": "pobrano", "paid": None, "cod": True}, True),
        ({"status": "wydrukowano", "paid": None}, True),
        ({"status": "nieoplacone"}, False),
        ({"status": "spakowano"}, False),
        ({"status": "wyslano"}, False),
        ({"status": "anulowano"}, False),
        ({"status": "wydrukowano", "age_days": 15}, False),
    ],
)
def test_ktore_zamowienia_trafiaja_na_liste(client, login, sizes, kwargs, listed):
    _order("o1", [(sizes[BELT], 1)], **kwargs)
    assert bool(_list(client)) is listed


def test_skan_dowolnej_rzeczy_z_listy_zdejmuje_ja(client, login, sizes):
    _order("o1", [(sizes[BELT], 1), (sizes[LEASH], 1)])
    result = _scan(client, LEASH)
    assert (result["status"], result["name"]) == ("picked", "Smycz Active M granatowa")
    assert [i["name"] for i in result["items"]] == ["Pas czarny"]


def test_zly_i_nieznany_kod_nie_zmieniaja_listy(client, login, sizes):
    _order("o1", [(sizes[BELT], 1)])
    other = _scan(client, OTHER)
    assert (other["status"], other["name"]) == ("not_needed", "Szelki Lumen L żółte")
    assert _scan(client, "123456")["status"] == "unknown"
    assert _list(client) == [("Pas czarny", 1)]


def test_kazda_sztuka_wymaga_skanu(client, login, sizes):
    _order("o1", [(sizes[BELT], 2)], age_days=1)
    _order("o2", [(sizes[BELT], 1)])
    assert [_scan(client, BELT)["order_id"] for _ in range(4)] == ["o1", "o1", "o2", None]
    assert _list(client) == []


def test_cofniecie_przywraca_jedna_sztuke(client, login, sizes):
    _order("o1", [(sizes[BELT], 1)])
    pick = _scan(client, BELT)
    body = {"order_id": pick["order_id"], "key": pick["key"]}
    assert client.post("/zbieranie/cofnij", json=body).get_json()["undone"] is True
    assert _list(client) == [("Pas czarny", 1)]
    assert client.post("/zbieranie/cofnij", json=body).get_json()["undone"] is False


def test_pozycja_bez_powiazania_schodzi_recznie(client, login, sizes):
    _order("o1", [(None, 1)])
    item = client.get("/zbieranie/lista").get_json()["items"][0]
    assert (item["name"], item["scannable"]) == ("Tytuł oferty", False)
    result = client.post("/zbieranie/recznie", json={"key": item["key"]}).get_json()
    assert (result["status"], result["items"]) == ("picked", [])


def test_zebrane_przetrwa_odtworzenie_pozycji(client, login, sizes):
    _order("o1", [(sizes[BELT], 1)])
    _scan(client, BELT)
    with get_session() as db:
        db.query(OrderProduct).filter_by(order_id="o1").delete()
        db.add(OrderProduct(order_id="o1", name="Tytuł oferty", quantity=1, product_size_id=sizes[BELT]))
    assert _list(client) == []


def test_skan_zbierania_nie_pakuje_zamowienia(client, login, sizes):
    _order("o1", [(sizes[BELT], 1)])
    _scan(client, BELT)
    with client.session_transaction() as sess:
        assert "last_product_scan" not in sess


def test_strona_i_skrot_na_glownej(client, login, sizes):
    _order("o1", [(sizes[BELT], 1)])
    assert "Zbieranie zamówień" in client.get("/zbieranie/").get_data(as_text=True)
    assert "/zbieranie/" in client.get("/").get_data(as_text=True)


def _tile(client):
    html = client.get("/").get_data(as_text=True)
    tile = html[html.index('id="to-pick-tile"'):]
    tile = tile[:tile.index("</a>")]
    assert 'href="/zbieranie/"' in tile and "Do zebrania" in tile
    return int(re.search(r"<h2[^>]*>(\d+)</h2>", tile).group(1))


def test_kafel_na_glownej_liczy_sztuki_do_zebrania(client, login, sizes):
    assert _tile(client) == 0
    _order("o1", [(sizes[BELT], 2), (sizes[LEASH], 1)])
    assert _tile(client) == 3
    _scan(client, BELT)
    assert _tile(client) == 2


def test_wymaga_logowania(client, app):
    assert client.get("/zbieranie/lista").status_code == 302
    assert client.post("/zbieranie/skan", json={"barcode": BELT}).status_code == 401
