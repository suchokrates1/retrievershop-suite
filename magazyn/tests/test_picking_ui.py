"""Ekran zbierania w przegladarce: skany, komunikaty glosowe i odswiezanie listy."""

from __future__ import annotations

import time
from datetime import datetime

import pytest

from magazyn.tests.test_stocktake_ui import (  # noqa: F401 - fixture live_server
    _login,
    _simulate_barcode_scan,
    live_server,
    pytestmark,
)

BELT, LEASH, OTHER = "6900000000101", "6900000000102", "6900000000103"

# Zapisuje komunikaty zamiast je odtwarzac
SPEECH_SPY = """
window.__said = [];
Object.defineProperty(window, 'speechSynthesis', { value: {
    cancel() {},
    speak(u) { window.__said.push([u.text, u.lang]); if (u.onstart) u.onstart(); },
} });
"""


def _add_order(order_id, items):
    from magazyn.db import get_session
    from magazyn.models.orders import Order, OrderProduct, OrderStatusLog

    with get_session() as db:
        db.add(Order(order_id=order_id, platform="allegro", payment_done=1, date_add=int(time.time())))
        db.flush()
        for size_id, quantity in items:
            db.add(OrderProduct(order_id=order_id, name="Tytuł", quantity=quantity, product_size_id=size_id))
        db.add(OrderStatusLog(order_id=order_id, status="wydrukowano", timestamp=datetime.now()))


def test_zbieranie_krok_po_kroku(page, live_server):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.products import Product, ProductSize

    app, port = live_server["app"], live_server["port"]
    with app.app_context():
        ids = {}
        with get_session() as db:
            for code, category, series, color, size in (
                (BELT, "Pas samochodowy", "Premium", "Czarny", "Uniwersalny"),
                (LEASH, "Smycz", "Active", "Granatowy", "M"),
                (OTHER, "Szelki", "Lumen", "Żółte", "L"),
            ):
                product = Product(category=category, series=series, color=color)
                product.sizes = [ProductSize(size=size, quantity=5, barcode=code)]
                db.add(product)
                db.flush()
                ids[code] = product.sizes[0].id
        _add_order("ui-1", [(ids[BELT], 2), (ids[LEASH], 1)])

    page.add_init_script(SPEECH_SPY)
    page.clock.install()
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/")
    page.click('a[aria-label="Zbieraj zamówienia"]')
    page.wait_for_url("**/zbieranie/")

    def heard(count):
        page.wait_for_function("(n) => window.__said.length >= n", arg=count, timeout=5000)
        said = page.evaluate("window.__said")
        assert len(said) == count and said[-1][1] == "pl-PL"
        return said[-1][0]

    def scan(code, count):
        _simulate_barcode_scan(page, code)
        page.clock.run_for(400)
        return heard(count)

    page.clock.run_for(100)
    assert heard(1) == "Szukamy: Pas czarny, 2 sztuki"
    # Rzecz spoza listy: tylko nazwa
    assert scan(OTHER, 2) == "Szelki Lumen L żółte"
    # Rzecz z listy, ale nie ta szukana
    assert scan(LEASH, 3) == (
        "Smycz Active M granatowa. Zebrano. Nadal szukamy: Pas czarny, 2 sztuki"
    )
    assert scan(BELT, 4) == "Pas czarny. Zebrano. Nadal szukamy: Pas czarny"
    assert scan(BELT, 5) == "Pas czarny. Zebrano. Wszystko zebrane"
    assert page.get_by_text("Nowe zamówienia pojawią się tu same").is_visible()

    page.get_by_role("button", name="Cofnij").click()
    assert heard(6) == "Cofnięto. Szukamy: Pas czarny"
    assert scan(BELT, 7) == "Pas czarny. Zebrano. Wszystko zebrane"

    # Nowa sprzedaz pojawia sie bez przeladowania strony
    with app.app_context():
        _add_order("ui-2", [(ids[LEASH], 1), (ids[OTHER], 1)])
    page.clock.run_for(11000)
    assert heard(8) == "Nowe zamówienie. Szukamy: Smycz Active M granatowa"
    page.get_by_role("button", name="Pomiń na razie").click()
    assert heard(9) == "Szukamy: Szelki Lumen L żółte"
    assert scan("99999", 10) == "Nieznany kod"
    # Wolniejszy skaner: kod trafia do pola i jest zatwierdzany Enterem
    page.fill("#picking-barcode", OTHER)
    page.press("#picking-barcode", "Enter")
    assert heard(11) == "Szelki Lumen L żółte. Zebrano. Kolejny: Smycz Active M granatowa"
