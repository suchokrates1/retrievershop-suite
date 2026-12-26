"""Stan ma schodzic z wlasciwego produktu i wracac tylko wtedy, gdy zszedl."""

import json
from datetime import datetime

import pytest

from magazyn.db import get_session
from magazyn.domain.inventory import ensure_fulfilled_order_sale
from magazyn.models.allegro import AllegroOffer
from magazyn.models.orders import Order, OrderProduct
from magazyn.models.products import Product, ProductSize, Sale
from magazyn.models.returns import Return
from magazyn.parsing import parse_product_info
from magazyn.services.order_sync import match_offer_link, match_product_to_warehouse
from magazyn.services.return_stock import restore_stock_for_return

BELT = "Pas samochodowy dla psa Truelove Premium"


@pytest.fixture
def messages(app, monkeypatch):
    sent = []
    monkeypatch.setattr("magazyn.notifications.send_messenger", lambda m: sent.append(m) or True)
    with app.app_context():
        yield sent


def _size(category, series, color, size="Uniwersalny", quantity=5, brand="Truelove"):
    with get_session() as db:
        product = Product(category=category, brand=brand, series=series, color=color)
        db.add(product)
        db.flush()
        ps = ProductSize(product_id=product.id, size=size, quantity=quantity, stock_value=quantity * 10)
        db.add(ps)
        db.flush()
        return ps.id


def _match(title):
    name, size, color = parse_product_info({"name": title})
    with get_session() as db:
        found = match_product_to_warehouse(db, name, color, size)
        return found.id if found else None


def _qty(ps_id):
    with get_session() as db:
        return db.get(ProductSize, ps_id).quantity


def _order(name, ps_id=None, auction_id=None, created=None, order_id="allegro_1"):
    with get_session() as db:
        order = Order(order_id=order_id, platform="allegro")
        if created:
            order.created_at = created
        db.add(order)
        db.flush()
        db.add(OrderProduct(order_id=order_id, name=name, quantity=1,
                            product_size_id=ps_id, auction_id=auction_id))
    return order_id


def _return(order_id, name, ps_id):
    with get_session() as db:
        ret = Return(
            order_id=order_id,
            status="delivered",
            items_json=json.dumps([{"name": name, "quantity": 1, "product_size_id": ps_id}]),
        )
        db.add(ret)
        db.flush()
        return ret.id


def test_zielony_pas_nie_schodzi_z_innego_koloru(messages):
    _size("Pas samochodowy", "Premium", "Czarny")
    pink = _size("Pas samochodowy", "Premium", "Różowy")
    green = _size("Pas samochodowy", "Premium", "zielony")
    assert _match(f"{BELT} stalowa zieleń") == green
    assert _match(f"{BELT} stalowy róż") == pink


@pytest.mark.parametrize(
    "title, category, series, color, size",
    [
        ("Kamizelka chłodząca dla średniego psa Truelove M liliowa", "Kamizelka", "Chłodząca", "liliowy", "M"),
        ("Szelki guard dla dużego psa Truelove Adventure Soft L fioletowe", "Szelki", "Adventure Soft", "fiolet", "L"),
        ("Szelki guard dla dużego psa Truelove Adventure Dog XL błękitne", "Szelki", "Adventure Dog", "Błękitny", "XL"),
        ("Szelki guard dla dużego psa Truelove Front Line Premium Cordura XL pomarańc", "Szelki", "Front Line Premium Cordura", "Pomarańczowy", "XL"),
    ],
)
def test_formy_kolorow_z_ofert(messages, title, category, series, color, size):
    _size(category, series, "Czarny", size)
    wanted = _size(category, series, color, size)
    assert _match(title) == wanted


def test_smycz_active_pro_bierze_rozmiar_z_opisu_psa(messages):
    medium = _size("Smycz", "Active Pro+", "bananowa", "M")
    large = _size("Smycz", "Active Pro+", "bananowa", "L")
    title = "Smycz przepinana dla {} psa Truelove Active Pro+ 250 cm bananowa"
    assert _match(title.format("średniego")) == medium
    assert _match(title.format("dużego")) == large


def test_linka_hexa_to_nie_smycz_handy(messages):
    handy = _size("Smycz", "Handy", "czerwona")
    red = _size("Linka", None, "czerwona", brand="Inna")
    orange = _size("Linka", None, "pomarańczowa", brand="Inna")
    title = "Smycz treningowa wodoodporna dla średniego psa Hexa 13mm, "
    assert _match(title + "5m czerwona") == red
    assert _match(title + "5m)pomarańczowa") == orange
    assert _match("Smycz automatyczna dla średniego psa Truelove Handy 5 metrów M czerwona") == handy


def test_bez_koloru_tylko_jednoznaczny_produkt(messages):
    only = _size("Szelki", "Tropical", "Turkusowy", "L")
    assert _match("Szelki guard dla dużego psa Truelove Tropical L") == only
    _size("Szelki", "Tropical", "fioletowe", "L")
    assert _match("Szelki guard dla dużego psa Truelove Tropical L") is None


def test_seria_nie_laczy_roznych_kategorii(messages):
    _size("Amortyzator", "Premium", "Czarny")
    assert _match(f"{BELT} czarny") is None


def test_powiazanie_oferty_z_kontrola_kategorii(messages):
    collar = _size("Obroża", "Active", "limonkowy", "3XL")
    vest = _size("Kamizelka", "Chłodząca", "żółta", "M")
    with get_session() as db:
        db.add(AllegroOffer(offer_id="10", title="a", price=1, product_size_id=collar))
        db.add(AllegroOffer(offer_id="11", title="b", price=1, product_size_id=vest))
    with get_session() as db:
        assert match_offer_link(db, "10", "Obroża dla psa Truelove Active 3XL żółta").id == collar
        assert match_offer_link(db, "11", "Kapok kamizelka ratunkowa Truelove Dive M żółta") is None


def test_stan_schodzi_z_powiazania_pozycji(messages):
    _size("Pas samochodowy", "Premium", "Czarny")
    linked = _size("Pas samochodowy", "Premium", "zielony")
    order = _order(f"{BELT} czarny", ps_id=linked)
    assert ensure_fulfilled_order_sale(order) is True
    assert ensure_fulfilled_order_sale(order) is False
    assert _qty(linked) == 4
    assert messages == []


def test_nierozpoznany_produkt_wysyla_alert(messages):
    order = _order("Cos zupelnie innego")
    ensure_fulfilled_order_sale(order)
    assert len(messages) == 1
    assert "STAN NIE ZDJETY" in messages[0] and "Cos zupelnie innego" in messages[0]


def test_anulacja_przed_wysylka_nie_dodaje_sztuki(messages):
    ps = _size("Szelki", "Tropical", "Turkusowy", "L")
    order = _order("Szelki", ps_id=ps)
    assert restore_stock_for_return(_return(order, "Szelki", ps)) is True
    assert _qty(ps) == 5


def test_zwrot_oddaje_sztuke_tylko_raz(messages):
    ps = _size("Szelki", "Tropical", "Turkusowy", "L")
    order = _order("Szelki", ps_id=ps)
    ensure_fulfilled_order_sale(order)
    assert _qty(ps) == 4
    restore_stock_for_return(_return(order, "Szelki", ps))
    restore_stock_for_return(_return(order, "Szelki", ps))
    assert _qty(ps) == 5
    with get_session() as db:
        assert db.query(Sale).filter_by(order_id=order).one().quantity_returned == 1


def test_stare_zamowienie_bez_powiazanej_sprzedazy_wraca(messages):
    ps = _size("Szelki", "Tropical", "Turkusowy", "L")
    order = _order("Szelki", ps_id=ps, created=datetime(2026, 5, 1))
    restore_stock_for_return(_return(order, "Szelki", ps))
    assert _qty(ps) == 6
