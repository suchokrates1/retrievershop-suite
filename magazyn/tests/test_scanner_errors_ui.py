"""Przegladarka: komunikaty glosowe skanera, historia produktu i CSRF."""

from __future__ import annotations

import time

from magazyn.tests.test_picking_ui import SPEECH_SPY
from magazyn.tests.test_stocktake_ui import (  # noqa: F401 - fixture live_server
    _login,
    _simulate_barcode_scan,
    live_server,
    pytestmark,
)

CODE = "6900000000999"


def _heard(page, count):
    page.wait_for_function("(n) => window.__said.length >= n", arg=count, timeout=5000)
    return page.evaluate("window.__said.at(-1)[0]")


def test_awaria_skanu_ma_wlasny_komunikat_glosowy(page, live_server):  # noqa: F811
    app, port = live_server["app"], live_server["port"]
    page.add_init_script(SPEECH_SPY)
    page.add_init_script(
        "window.__failed = 0;"
        "document.addEventListener('barcode:failed', () => { window.__failed += 1; });"
    )
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/scan_barcode")

    scans = "**/barcode_scan"
    cases = [
        (lambda route: route.abort(), "Brak połączenia. Zeskanuj ponownie"),
        (lambda route: route.fulfill(status=500, body="x"), "Błąd serwera. Zeskanuj ponownie"),
        (
            lambda route: route.fulfill(status=400, body="<h1>CSRF</h1>"),
            "Sesja wygasła. Zaloguj się ponownie",
        ),
    ]
    for number, (handler, speech) in enumerate(cases, start=1):
        page.route(scans, handler)
        _simulate_barcode_scan(page, CODE)
        assert _heard(page, number) == speech
        page.unroute(scans)
    assert page.evaluate("window.__failed") == 0

    page.context.clear_cookies()
    _simulate_barcode_scan(page, CODE)
    assert _heard(page, 4) == "Sesja wygasła. Zaloguj się ponownie"

    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/scan_barcode")
    _simulate_barcode_scan(page, CODE)
    assert _heard(page, 1) == "Nie rozpoznano. Zeskanuj ponownie"
    assert page.evaluate("window.__failed") == 1


def test_historia_produktu_pokazuje_html_jako_tekst(page, live_server):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.orders import Order, OrderProduct
    from magazyn.models.products import Product, ProductSize

    app, port = live_server["app"], live_server["port"]
    name = "<img src=x onerror=\"window.__xss=1\">"
    with app.app_context(), get_session() as db:
        product = Product(category="Szelki", color="Czarny")
        product.sizes = [ProductSize(size="M", quantity=1, barcode="6900000000777")]
        db.add(product)
        db.flush()
        product_id, size_id = product.id, product.sizes[0].id
        for number in range(60):
            order_id = f"xss-{number}"
            db.add(Order(order_id=order_id, customer_name=name, date_add=int(time.time()) - number))
            db.flush()
            db.add(OrderProduct(order_id=order_id, name="x", quantity=1, product_size_id=size_id))

    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/product/{product_id}")
    before = page.locator("tr.clickable-row").count()
    page.locator("[x-data*=\"'orders'\"] button").click()
    page.wait_for_function(
        "(n) => document.querySelectorAll('tr.clickable-row').length > n", arg=before
    )
    last = page.locator("tr.clickable-row").last
    assert name in last.inner_text()
    assert last.locator("a").get_attribute("href").startswith("/order/xss-")
    assert page.evaluate("window.__xss") is None


def test_mapowanie_oplat_zapisuje_sie_z_wlaczonym_csrf(page, live_server):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.allegro import AllegroBillingType

    app, port = live_server["app"], live_server["port"]
    with app.app_context(), get_session() as db:
        db.add(AllegroBillingType(type_id="TST", name="Test"))
    _login(page, port, app)
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        page.goto(f"http://127.0.0.1:{port}/stats/billing-types")
        with page.expect_response("**/api/stats/billing-types/TST") as saved:
            page.locator("button", has_text="Zapisz").first.click()
        assert saved.value.status == 200
    finally:
        app.config["WTF_CSRF_ENABLED"] = False
