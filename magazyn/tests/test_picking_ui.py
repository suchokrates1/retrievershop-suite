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
    page.get_by_text("Nowe zamówienia pojawią się tu same").wait_for(timeout=5000)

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
    assert scan("99999", 10) == "Nie rozpoznano. Zeskanuj ponownie"
    # Po dotknieciu ekranu skaner sam odzyskuje ukryte pole, wiec przerwy w kodzie nie szkodza
    page.clock.run_for(600)
    assert page.evaluate("document.activeElement.id") == "barcode-scanner-input"
    assert page.locator(".picking input").count() == 0
    page.fill("#barcode-scanner-input", OTHER)
    page.press("#barcode-scanner-input", "Enter")
    assert heard(11) == "Szelki Lumen L żółte. Zebrano. Kolejny: Smycz Active M granatowa"


def _keys(page, code, gaps=None, *, delay=5):
    """Prawdziwe klawisze ze skanera; ``gaps`` to przerwa (ms) przed znakiem o danym numerze."""
    for index, char in enumerate(code):
        if gaps and index in gaps:
            page.wait_for_timeout(gaps[index])
        page.keyboard.press(char)
        page.wait_for_timeout(delay)
    page.keyboard.press("Enter")


def test_pakowanie_glosem_i_skaner_z_przerwami(page, live_server):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.printing import PrintedOrder
    from magazyn.models.products import Product, ProductSize

    belt, leash = "6900000000201", "6900000000202"
    app, port = live_server["app"], live_server["port"]
    with app.app_context():
        with get_session() as db:
            ids = []
            for code, category, series, color, size in (
                (belt, "Pas samochodowy", "Premium", "Różowy", "Uniwersalny"),
                (leash, "Smycz", "Handy", "czarna", "Uniwersalny"),
            ):
                product = Product(category=category, series=series, color=color)
                product.sizes = [ProductSize(size=size, quantity=5, barcode=code)]
                db.add(product)
                db.flush()
                ids.append(product.sizes[0].id)
        _add_order("ui-pack", [(ids[0], 1)])
        _add_order("ui-many", [(ids[0], 2), (ids[1], 1)])
        with get_session() as db:
            db.add(PrintedOrder(
                order_id="ui-pack", printed_at="2026-12-27T10:00:00",
                last_order_data='{"products": [], "package_ids": ["PACK777888"], "shipping": "Paczkomat"}',
            ))
            db.add(PrintedOrder(
                order_id="ui-many", printed_at="2026-12-27T10:00:00",
                last_order_data='{"products": [], "package_ids": ["PACK999000"], "shipping": "Kurier"}',
            ))

    page.add_init_script(SPEECH_SPY)
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/")

    def heard(count):
        page.wait_for_function("(n) => window.__said.length >= n", arg=count, timeout=5000)
        said = page.evaluate("window.__said")
        assert len(said) == count
        return said[-1][0]

    _keys(page, "PACK777888")
    assert heard(1) == "Paczkomat zawiera: Pas różowy"
    # Przerwy, ktore wczesniej ucinaly poczatek kodu
    _keys(page, leash, {3: 120, 8: 200})
    assert heard(2) == "Smycz Handy czarna"
    # Przerwa dluzsza niz limit: ratuje tresc ukrytego pola
    _keys(page, belt, {6: 450})
    assert heard(3) == "Pas różowy. Spakowano"
    _keys(page, belt[5:])
    assert heard(4) == "Nie rozpoznano. Zeskanuj ponownie"

    # Kilka sztuk: postep po trafieniu, sama nazwa przy nadmiarowej
    for number, (code, text) in enumerate((
        ("PACK999000", "Kurier zawiera: Pas różowy, 2 sztuki, Smycz Handy czarna"),
        (leash, "Smycz Handy czarna. Spakowane 1 z 3"),
        (leash, "Smycz Handy czarna"),
        (belt, "Pas różowy. Spakowane 2 z 3"),
        (belt, "Pas różowy. Spakowano"),
    ), start=5):
        _keys(page, code)
        assert heard(number) == text

    # Bez pola na kod przerwy w skanie tez nie szkodza
    page.evaluate("document.getElementById('barcode-scanner-input').remove(); document.activeElement.blur()")
    _keys(page, leash, {4: 150})
    assert heard(10) == "Smycz Handy czarna"

    # Zwykle pisanie w polu formularza nie jest skanem
    page.evaluate("document.body.insertAdjacentHTML('afterbegin', '<input id=\"zwykle\">')")
    page.focus("#zwykle")
    _keys(page, "smycz", delay=90)
    page.wait_for_timeout(300)
    assert page.input_value("#zwykle") == "smycz"
    assert len(page.evaluate("window.__said")) == 10


# Jak telefon przed pierwszym dotknieciem: przegladarka odmawia mowienia
SPEECH_BLOCKED = """
window.__said = [];
window.__allowed = false;
Object.defineProperty(window, 'speechSynthesis', { value: {
    cancel() {},
    speak(u) {
        if (!window.__allowed) { u.onerror({ error: 'not-allowed' }); return; }
        window.__said.push(u.text);
        if (u.onstart) u.onstart();
    },
} });
"""


@pytest.mark.parametrize("width,height", [(320, 568), (390, 760)])
def test_zbieranie_na_telefonie(page, live_server, width, height):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.products import Product, ProductSize

    app, port = live_server["app"], live_server["port"]
    with app.app_context():
        with get_session() as db:
            ids = []
            for category, series, color in (
                ("Szelki", "Front Line Premium", "Pomarańczowe"),
                *(("Smycz", "Active", color) for color in (
                    "Granatowa", "Czarna", "Czerwona", "Zielona", "Fioletowa", "Szara", "Brązowa", "Biała",
                )),
            ):
                product = Product(category=category, series=series, color=color)
                product.sizes = [ProductSize(size="XL", quantity=9, barcode=f"69{width}{len(ids)}0000")]
                db.add(product)
                db.flush()
                ids.append(product.sizes[0].id)
        _add_order(f"ui-tel-{width}", [(ids[0], 2), *((size_id, 1) for size_id in ids[1:])])

    page.set_viewport_size({"width": width, "height": height})
    page.add_init_script(SPEECH_BLOCKED)
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/zbieranie/")

    label = page.locator("#picking-label")
    page.get_by_text("Dotknij, żeby włączyć głos").wait_for(timeout=5000)
    page.evaluate("window.__allowed = true")
    label.click()
    page.get_by_text("Dotknij, żeby powtórzyć").wait_for(timeout=5000)
    assert len(page.evaluate("window.__said")) == 1

    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    name = page.locator("#picking-current")
    assert name.evaluate("(e) => e.scrollWidth <= e.clientWidth && parseFloat(getComputedStyle(e).fontSize) >= 32")
    # Ekran stoi w miejscu, przewija sie tylko lista
    positions = """() => ['#picking-label', '.pick-actions', '#picking-total'].map(
        (q) => document.querySelector(q).getBoundingClientRect().top)"""
    before = page.evaluate(positions)
    items = page.locator("#picking-next")
    items.hover()
    page.mouse.wheel(0, 5000)
    page.wait_for_function("document.querySelector('#picking-next').scrollTop > 0", timeout=5000)
    label.hover()
    page.mouse.wheel(0, 5000)
    page.wait_for_timeout(300)
    assert page.evaluate(positions) == before
    assert page.evaluate("[document.body, document.documentElement, document.querySelector('.pick-body')]"
                         ".every((e) => e.scrollTop === 0)")

    actions = page.locator(".pick-actions").bounding_box()
    assert actions["y"] + actions["height"] <= height
    for text in ("Pomiń na razie", "Zebrane bez skanu"):
        assert page.get_by_role("button", name=text, exact=True).bounding_box()["height"] >= 60
    last = items.locator("li").last.bounding_box()
    assert last["y"] + last["height"] <= actions["y"] + 1
