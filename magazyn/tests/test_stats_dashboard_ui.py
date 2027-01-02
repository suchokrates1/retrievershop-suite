"""Przegladarka: sekcje panelu statystyk wczytuja sie jedna wspolna funkcja."""

from __future__ import annotations

import json
import re

from magazyn.tests.test_stocktake_ui import _login, live_server, pytestmark  # noqa: F401

SECTIONS = {
    "returns", "logistics", "products", "competition", "order-funnel", "shipment-errors",
    "customer-support", "invoice-coverage", "ads-offer-analytics", "refund-timeline",
    "offer-publication-history",
}
STATE = "Alpine.$data(document.querySelector('[x-data*=\"stats\" i]'))"


def test_sekcje_wczytuja_sie_i_odswiezaja(page, live_server):  # noqa: F811
    app, port = live_server["app"], live_server["port"]
    calls: list[str] = []
    page.on("request", lambda request: calls.append(request.url))
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/stats")
    page.wait_for_function(f"{STATE}.loading === false")

    def requested() -> set[str]:
        return {
            match.group(1) for url in calls
            if (match := re.search(r"/api/stats/([\w-]+)\?", url)) and match.group(1) in SECTIONS
        }

    for section in page.locator(".lazy-section").all():
        section.scroll_into_view_if_needed()
        page.wait_for_timeout(60)
    page.wait_for_function(
        f"Object.entries({STATE}).filter(([k, v]) => k.endsWith('Loading') && v).length === 0"
    )
    assert requested() == SECTIONS
    assert page.evaluate(f"{STATE}.orderFunnelLoaded && {STATE}.returnsLoaded")
    # Bez tokenu Allegro ta sekcja pokazuje powod z serwera, nie sam kod HTTP.
    assert "Brak tokenu Allegro" in page.evaluate(f"{STATE}.adsOfferAnalyticsError")

    calls.clear()
    page.evaluate(f"{STATE}.refreshAll()")
    assert requested() == SECTIONS
    assert page_errors == []


def test_spozniona_odpowiedz_nie_nadpisuje_nowszej(page, live_server):  # noqa: F811
    app, port = live_server["app"], live_server["port"]
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/stats")
    page.wait_for_function(f"{STATE}.loading === false")
    held: list = []
    page.route("**/api/stats/products?*", lambda route: held.append(route))
    page.evaluate(f"void ({STATE}.loadSection('products'), {STATE}.loadSection('products'))")
    page.wait_for_timeout(200)
    assert len(held) == 2

    def answer(route, name):
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "data": {"rows": [], "marker": name}}),
        )

    answer(held[1], "nowa")
    page.wait_for_function(f"{STATE}.productsData.marker === 'nowa'")
    answer(held[0], "stara")
    page.wait_for_timeout(200)
    assert page.evaluate(f"{STATE}.productsData.marker") == "nowa"
