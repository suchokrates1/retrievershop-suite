"""Przegladarka: kazdy blad przy skanowaniu slychac, a szybkie skany ida po kolei."""

from __future__ import annotations

import time
from datetime import datetime

from magazyn.tests.test_picking_ui import SPEECH_SPY, _add_order
from magazyn.tests.test_stocktake_ui import (  # noqa: F401 - fixture live_server
    _login,
    live_server,
    pytestmark,
)

LOGIN_AGAIN = "Sesja wygasła. Zaloguj się ponownie"

# Liczy rownoczesne zadania i spowalnia je, jak slaby zasieg w magazynie
SLOW_FETCH = """
window.__active = 0; window.__most = 0;
const realFetch = window.fetch;
window.fetch = async (...args) => {
    if (!String(args[0]).endsWith("_scan")) return realFetch(...args);
    window.__active += 1; window.__most = Math.max(window.__most, window.__active);
    await new Promise((resolve) => setTimeout(resolve, 150));
    try { return await realFetch(...args); } finally { window.__active -= 1; }
};
"""

WAKE_LOCK_SPY = """
window.__locks = 0;
Object.defineProperty(navigator, 'wakeLock', { value: {
    request: async () => { window.__locks += 1; return new EventTarget(); },
} });
"""


def _heard(page, count):
    page.wait_for_function("(n) => window.__said.length >= n", arg=count, timeout=8000)
    said = page.evaluate("window.__said")
    assert len(said) == count and said[-1][1] == "pl-PL"
    return said[-1][0]


def _scan(page, *codes):
    page.evaluate(
        "(codes) => codes.forEach((barcode) => document.dispatchEvent("
        "new CustomEvent('barcode:scan', { detail: { barcode } })))",
        list(codes),
    )


def _product(app, code, series):
    from magazyn.db import get_session
    from magazyn.models.products import Product, ProductSize

    with app.app_context(), get_session() as db:
        product = Product(category="Smycz", series=series, color="Czarny")
        product.sizes = [ProductSize(size="M", quantity=5, barcode=code)]
        db.add(product)
        db.flush()
        return product.sizes[0].id


def test_szybkie_skany_nie_gubia_stanu_pakowania(page, live_server):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.orders import OrderStatusLog
    from magazyn.models.printing import PrintedOrder

    app, port = live_server["app"], live_server["port"]
    size_id = _product(app, "6900000000555", "Active")
    with app.app_context():
        _add_order("fast-1", [(size_id, 3)])
        with get_session() as db:
            db.add(PrintedOrder(
                order_id="fast-1", printed_at=datetime.now(),
                last_order_data='{"order_id": "fast-1", "delivery_package_nr": "PACZKA777"}',
            ))

    page.add_init_script(SPEECH_SPY)
    page.add_init_script(SLOW_FETCH)
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/")
    _scan(page, "PACZKA777", "6900000000555", "6900000000555", "6900000000555")
    assert _heard(page, 4).endswith("Spakowano")
    assert [text.split(". ")[-1] for text, _lang in page.evaluate("window.__said")][1:] == [
        "Spakowane 1 z 3", "Spakowane 2 z 3", "Spakowano",
    ]
    assert page.evaluate("window.__most") == 1
    with app.app_context(), get_session() as db:
        statuses = [row.status for row in db.query(OrderStatusLog).filter_by(order_id="fast-1")]
    assert statuses.count("spakowano") == 1

    # Nastepna strona nie powtarza komunikatow ze skanow
    page.goto(f"http://127.0.0.1:{port}/scan_logs")
    assert "Znaleziono produkt" not in page.inner_text("main")


def test_bledy_inwentaryzacji_slychac(page, live_server):  # noqa: F811
    from magazyn.db import get_session
    from magazyn.models.stocktakes import Stocktake

    app, port = live_server["app"], live_server["port"]
    with app.app_context(), get_session() as db:
        stocktake = Stocktake(status="in_progress")
        db.add(stocktake)
        db.flush()
        stocktake_id = stocktake.id
    page.add_init_script(SPEECH_SPY)
    page.add_init_script(WAKE_LOCK_SPY)
    page.on("dialog", lambda dialog: dialog.accept())
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/stocktake/{stocktake_id}/scan")
    page.wait_for_function("window.__locks === 1")

    page.click("#btn-undo")
    assert _heard(page, 1) == "Brak skanów do cofnięcia"
    page.select_option("#manual-product", index=1)
    page.click("#btn-manual-add")
    assert _heard(page, 2).endswith("Nadwyżka!") or " z " in _heard(page, 2)
    page.click("#btn-undo")
    assert _heard(page, 3).startswith("Cofnięto. ")

    page.route("**/undo", lambda route: route.abort())
    page.click("#btn-undo")
    assert _heard(page, 4) == "Brak połączenia. Spróbuj ponownie"
    page.route("**/finish", lambda route: route.fulfill(status=500, body="x"))
    page.get_by_role("button", name="Zakończ").click()
    assert _heard(page, 5) == "Błąd serwera. Spróbuj ponownie"
    page.unroute("**/finish")

    page.context.clear_cookies()
    page.get_by_role("button", name="Zakończ").click()
    assert _heard(page, 6) == LOGIN_AGAIN

    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/stocktake/{stocktake_id}/scan")
    page.get_by_role("button", name="Zakończ").click()
    page.wait_for_url(f"**/stocktake/{stocktake_id}/report", timeout=8000)


def test_zbieranie_mowi_ze_lista_jest_nieaktualna(page, live_server):  # noqa: F811
    app, port = live_server["app"], live_server["port"]
    size_id = _product(app, "6900000000666", "Lumen")
    with app.app_context():
        _add_order(f"voice-{int(time.time())}", [(size_id, 1)])
    page.add_init_script(SPEECH_SPY)
    page.clock.install()
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/zbieranie/")
    page.clock.run_for(100)
    assert _heard(page, 1).startswith("Szukamy: ")

    page.route("**/zbieranie/lista", lambda route: route.abort())
    page.clock.run_for(10500)
    assert _heard(page, 2) == "Lista może być nieaktualna. Brak połączenia. Spróbuj ponownie"
    page.clock.run_for(20500)  # kolejne nieudane odswiezenia juz milcza
    page.unroute("**/zbieranie/lista")
    page.clock.run_for(10500)
    assert _heard(page, 3) == "Połączenie wróciło"

    page.context.clear_cookies()
    page.clock.run_for(10500)
    assert _heard(page, 4) == f"Lista może być nieaktualna. {LOGIN_AGAIN}"
    assert LOGIN_AGAIN in page.inner_text("#picking-problem")
