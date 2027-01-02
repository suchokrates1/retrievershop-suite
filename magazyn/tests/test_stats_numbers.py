"""Liczby w statystykach i na pulpicie, sprawdzone na znanych danych."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from magazyn import allegro_api, stats
from magazyn.allegro_api import billing
from magazyn.db import get_session
from magazyn.domain.dashboard import DashboardService, TimeRanges
from magazyn.domain.financial import FinancialCalculator, months_in_period
from magazyn.models.orders import Order, OrderEvent, OrderProduct, OrderStatusLog
from magazyn.models.products import Product, ProductSize
from magazyn.models.returns import Return
from magazyn.models.settings import FixedCost
from magazyn.models.shipments import ShipmentError
from magazyn.services import login_limit
from magazyn.services.order_status import add_order_status
from magazyn.services.print_agent_status import set_print_error_status
from magazyn.woocommerce_api.orders import parse_woo_order_to_data

FEB_10 = datetime(2026, 2, 10, 12)
FEBRUARY = "date_from=2026-02-01&date_to=2026-02-28"


@pytest.fixture(autouse=True)
def _no_cache(monkeypatch):
    stats._FAST_CACHE.clear()
    monkeypatch.setattr(stats.settings_store, "get", lambda key, default=None: default)


def _order(order_id, when=FEB_10, *, paid=100, platform="allegro", size_id=None, quantity=1, **fields):
    """Zamowienie z kosztem zakupu zapisanym w cache zysku."""
    with get_session() as db:
        db.add(Order(
            order_id=order_id, platform=platform, date_add=int(when.timestamp()),
            payment_done=Decimal(paid), **fields,
        ))
        db.flush()
        db.add(OrderProduct(
            order_id=order_id, name="Szelki", quantity=quantity,
            price_brutto=Decimal(paid) / quantity, product_size_id=size_id,
        ))


def _log(order_id, status, when):
    with get_session() as db:
        db.add(OrderStatusLog(order_id=order_id, status=status, timestamp=when))


def _stats(client, name, query=FEBRUARY):
    response = client.get(f"/api/stats/{name}?{query}")
    assert response.status_code == 200, response.get_json()
    return response.get_json()


# --- zysk i koszty stale --------------------------------------------------------


@pytest.mark.parametrize("start, end, months", [
    ((2026, 2, 1), (2026, 3, 1), "1"),
    ((2026, 1, 1), (2026, 4, 1), "3"),
    ((2026, 2, 1), (2026, 2, 15), "0.5"),
    ((2026, 3, 1), (2026, 4, 1), "1"),  # zmiana czasu w srodku
])
def test_miesiace_w_okresie(start, end, months):
    result = months_in_period(datetime(*start).timestamp(), datetime(*end).timestamp())
    assert result.quantize(Decimal("0.0001")) == Decimal(months)


def test_koszty_stale_zaleza_od_dlugosci_okresu(app, client, login):
    with get_session() as db:
        db.add(FixedCost(name="Magazyn", amount=Decimal("280")))

    def fixed(query):
        return -_stats(client, "profit", query)["data"]["waterfall"][4]["value"]

    assert fixed(FEBRUARY) == 280
    assert fixed("date_from=2026-02-01&date_to=2026-02-07") == 70
    assert fixed("date_from=2026-01-01&date_to=2026-02-28") == 560


def test_filtr_platformy_obejmuje_caly_zysk(app, client, login):
    with get_session() as db:
        db.add(FixedCost(name="Magazyn", amount=Decimal("280")))
    _order("a1", paid=100)
    _order("w1", paid=300, platform="manual")

    everything = _stats(client, "profit")["data"]
    manual = _stats(client, "profit", FEBRUARY + "&platform=manual")["data"]
    assert everything["waterfall"][0]["value"] == 400
    assert manual["waterfall"][0]["value"] == 300
    assert manual["waterfall"][2]["value"] == 0  # bez prowizji Allegro
    assert manual["waterfall"][4]["value"] == 0  # koszty stale tylko w calosci firmy
    for data in (everything, manual):
        steps = data["waterfall"]
        assert steps[-2]["cumulative"] == pytest.approx(steps[-1]["value"])
        assert data["summary"]["net_profit"] == steps[-1]["value"]


def test_reklama_obniza_zysk_allegro(app, client, login, monkeypatch):
    monkeypatch.setattr(
        stats.settings_store, "get",
        lambda key, default=None: "t" if key == "ALLEGRO_ACCESS_TOKEN" else default,
    )
    monkeypatch.setattr(allegro_api, "get_period_ads_cost", lambda *_a: {"total_cost": Decimal(40)})
    without = _stats(client, "profit", FEBRUARY + "&platform=manual")["data"]["summary"]
    with_ads = _stats(client, "profit")["data"]["summary"]
    assert with_ads["net_profit"] == without["net_profit"] - 40


# --- logistyka -------------------------------------------------------------------


@pytest.mark.parametrize("name", [
    "overview", "sales", "profit", "refund-timeline", "returns", "logistics", "products",
    "competition", "offer-publication-history", "order-funnel", "shipment-errors",
    "customer-support", "invoice-coverage",
])
def test_odpowiedz_z_cache_jest_taka_sama(app, client, login, name):
    _order("c1")
    first, second = _stats(client, name), _stats(client, name)
    assert (first["meta"]["cache"], second["meta"]["cache"]) == ("miss", "hit")
    for key in ("ok", "data", "filters", "errors"):
        assert first[key] == second[key]


def test_doreczenie_po_koncu_okresu_liczy_sie(app, client, login):
    sent = datetime(2026, 2, 27, 12)
    _order("l1", sent, delivery_package_nr="1")
    _order("l2", sent, delivery_package_nr="2")
    _log("l1", "wyslano", sent)
    _log("l1", "dostarczono", datetime(2026, 3, 2, 12))
    _log("l2", "wyslano", sent)
    summary = _stats(client, "logistics")["data"]["summary"]
    assert (summary["shipped_total"], summary["delivered_total"], summary["in_transit"]) == (2, 1, 1)
    assert summary["avg_lead_time_hours"] == 72


def test_lejek_nie_liczy_dnia_po_okresie(app, client, login):
    _order("f1", datetime(2026, 2, 28, 23, 30))
    _order("f2", datetime(2026, 3, 1, 10))
    with get_session() as db:
        for number, (order_id, kind, when) in enumerate((
            ("f1", "BOUGHT", datetime(2026, 2, 28, 23, 30)),
            ("f1", "READY_FOR_PROCESSING", datetime(2026, 3, 1, 1, 30)),
            ("f2", "BOUGHT", datetime(2026, 3, 1, 10)),
        )):
            db.add(OrderEvent(
                order_id=order_id, event_type=kind, occurred_at=when,
                allegro_event_id=str(number),
            ))
    data = _stats(client, "order-funnel")["data"]
    assert data["total_orders"] == 1
    assert data["transitions"]["BOUGHT_to_READY_FOR_PROCESSING"]["avg_hours"] == 2


def test_bledy_przesylek_zapisuja_sie_i_zamykaja(app, client, login):
    import logging

    now = datetime.now()
    _order("e1", now, delivery_method="Paczkomat")
    _log("e1", "pobrano", now - timedelta(days=1))
    for note in ("brak odpowiedzi", "zly telefon"):
        set_print_error_status("e1", note, logging.getLogger(), error_type="incomplete_receiver")
    today = f"date_from={now:%Y-%m-%d}&date_to={now:%Y-%m-%d}"
    data = _stats(client, "shipment-errors", today)["data"]
    assert (data["total_errors"], data["unresolved_total"]) == (1, 1)
    assert data["by_error_type"] == {"Brak danych odbiorcy": 1}
    assert data["by_delivery_method"] == {"Paczkomat": 1}

    with get_session() as db:
        add_order_status(db, "e1", "wydrukowano", send_email=False)
    with get_session() as db:
        error = db.query(ShipmentError).one()
        assert error.resolved and error.error_message == "zly telefon"


# --- zwroty ------------------------------------------------------------------------


def test_odsetek_zwrotow_liczy_zamowienia_i_jest_jeden(app, client, login):
    for number in range(4):
        _order(f"r{number}")
    with get_session() as db:
        db.add_all([
            Return(order_id="r0", status="completed"), Return(order_id="r0", status="pending"),
            Return(order_id="r1", status="cancelled"),
        ])
    assert _stats(client, "returns")["data"]["summary"]["returns_rate"] == 25
    assert _stats(client, "overview")["data"]["kpi"]["returns_rate"]["value"] == 25


# --- oplaty Allegro --------------------------------------------------------------------


def _pages(monkeypatch, entries):
    calls = []

    def fetch(_token, limit=100, offset=0, **filters):
        calls.append(offset)
        return {"billingEntries": entries[offset:offset + limit]}

    monkeypatch.setattr(billing, "fetch_billing_entries", fetch)
    return calls


def test_wszystkie_strony_oplat(monkeypatch):
    calls = _pages(monkeypatch, [
        {"type": {"id": "NSP"}, "value": {"amount": "-1.00"}, "occurredAt": "2026-01-31T23:30:00Z"}
    ] * 250)
    result = billing.get_period_ads_cost("t", "od", "do")
    assert result["total_cost"] == 250
    assert calls == [0, 100, 200]


def test_nieznana_oplata_jest_raz(monkeypatch):
    _pages(monkeypatch, [{"type": {"id": "XYZ", "name": "Nowa"}, "value": {"amount": "-3.00"}}])
    summary = billing.get_order_billing_summary("t", "o")
    assert summary["other_fees"] == summary["total_fees"] == 3
    assert [row["type_id"] for row in summary["fee_details"]] == ["XYZ"]


def test_granice_okresu_maja_strefe():
    since, until = billing.billing_period(datetime(2026, 7, 1), datetime(2026, 8, 1))
    assert datetime.fromisoformat(since).timestamp() == datetime(2026, 7, 1).timestamp()
    assert datetime.fromisoformat(until).timestamp() == datetime(2026, 8, 1).timestamp() - 1


def test_oplaty_sklepu_maja_nazwe_na_karcie(app, client, login):
    _order("woo_77", platform="woocommerce", external_order_id="77", payment_method="BLIK")
    page = client.get("/order/woo_77").get_data(as_text=True)
    assert "<strong>Operator platnosci:</strong>" in page
    assert "<strong>InPost (sprzedawca):</strong>" in page


# --- pulpit -------------------------------------------------------------------------------


def _dashboard(monkeypatch, now):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr("magazyn.domain.dashboard.datetime", Clock)
    return TimeRanges.create()


def test_trend_porownuje_te_sama_czesc_tygodnia(app, monkeypatch):
    _dashboard(monkeypatch, datetime(2026, 2, 10, 12))  # wtorek, poludnie
    _order("t1", datetime(2026, 2, 9, 9))
    _order("p1", datetime(2026, 2, 2, 0, 30))  # poniedzialek tuz po polnocy
    _order("p2", datetime(2026, 2, 3, 18))  # wtorek po poludniu: jeszcze nie ten moment
    _order("p3", datetime(2026, 2, 6, 9))
    with get_session() as db:
        trends = DashboardService(db, stats.settings_store).get_trends()
    assert (trends.prev_week_orders, trends.orders_change, trends.revenue_change) == (1, 0, 0)


def test_wolno_rotujace_z_30_dni_i_po_rozmiarze(app, monkeypatch):
    _dashboard(monkeypatch, datetime(2026, 2, 2, 12))
    with get_session() as db:
        product = Product(category="Szelki", color="Czarny")
        product.sizes = [
            ProductSize(size=size, quantity=9, barcode=f"690000000010{number}")
            for number, size in enumerate("SML")
        ]
        db.add(product)
        db.flush()
        small, medium, _large = (size.id for size in product.sizes)
    _order("s1", datetime(2026, 1, 20), size_id=small, quantity=2)  # poprzedni miesiac
    _order("s2", datetime(2025, 12, 1), size_id=medium, quantity=5)  # dawniej niz 30 dni
    with get_session() as db:
        rows = DashboardService(db, stats.settings_store).get_slow_movers()
    assert sorted(row["sold_30d"] for row in rows) == [0, 0]
    assert all(" S" not in row["name"].upper().split("SZELKI")[-1].split("CZARNE")[0] for row in rows)


def test_koszty_stale_na_pulpicie_od_poczatku_miesiaca(app):
    with get_session() as db:
        db.add(FixedCost(name="Magazyn", amount=Decimal("280")))
    with get_session() as db:
        start = datetime(2026, 2, 1).timestamp()
        summary = FinancialCalculator(db, stats.settings_store).get_period_summary(
            int(start), int(start) + 3600, fixed_cost_months=Decimal("1")
        )
    assert summary.fixed_costs == 280


# --- data zamowien Woo ------------------------------------------------------------------------


def test_zamowienie_po_polnocy_ma_wlasciwy_dzien():
    order = {"id": 5, "date_created_gmt": "2026-07-19T22:30:00", "date_created": "2026-07-20T00:30:00"}
    utc = datetime.fromisoformat("2026-07-19T22:30:00+00:00").timestamp()
    assert parse_woo_order_to_data(order)["date_add"] == utc
    local = parse_woo_order_to_data({"id": 5, "date_created": "2026-07-20T00:30:00"})["date_add"]
    assert local == datetime(2026, 7, 20, 0, 30).timestamp()


# --- logowanie ------------------------------------------------------------------------------------


def _try_login(client, password="zle", address="1.1.1.1", username="tester"):
    response = client.post(
        "/login", data={"username": username, "password": password},
        headers={"CF-Connecting-IP": address}, follow_redirects=True,
    )
    return response.get_data(as_text=True)


def test_seria_zlych_hasel_jest_wstrzymana(app, client):
    from werkzeug.security import generate_password_hash

    from magazyn.models.users import User

    with get_session() as db:
        db.add(User(username="anna", password=generate_password_hash("dobre", "pbkdf2:sha256:1")))
    for _ in range(login_limit.MAX_PER_ADDRESS):
        assert "Niepoprawna" in _try_login(client, username="anna")
    assert "Za dużo" in _try_login(client, "dobre", username="anna")
    # Inny adres, np. magazyn, loguje sie normalnie
    page = _try_login(client, "dobre", address="2.2.2.2", username="anna")
    assert "Za dużo" not in page and "Niepoprawna" not in page


def test_limit_mija_i_nie_zostawia_smieci(app, client, monkeypatch):
    from sqlalchemy import text

    for _ in range(login_limit.MAX_PER_ADDRESS):
        _try_login(client)
    assert "Za dużo" in _try_login(client)
    later = time.time() + login_limit.WINDOW_SECONDS
    monkeypatch.setattr(login_limit.time, "time", lambda: later)
    assert "Niepoprawna" in _try_login(client)
    with get_session() as db:
        rows = db.execute(text("SELECT key FROM agent_state WHERE key LIKE 'login:%'")).all()
    assert len(rows) == 2


def test_dziennik_czyta_tylko_koniec(app, client, login, monkeypatch, tmp_path):
    from magazyn.app import label_agent

    log = tmp_path / "agent.log"
    log.write_text("\n".join(f"wpis-{n}." for n in range(1000)), encoding="utf-8")
    monkeypatch.setattr(label_agent.config, "log_file", str(log), raising=False)
    page = client.get("/logs").get_data(as_text=True)
    assert "wpis-999." in page and "wpis-800." in page and "wpis-799." not in page


def test_rownolegle_proby_logowania_nie_gubia_licznika(postgres):
    from concurrent.futures import ThreadPoolExecutor

    from flask import Flask

    def attempt(_number):
        with Flask(__name__).test_request_context("/"), get_session() as db:
            login_limit.count_failed_login(db, "anna")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(attempt, range(login_limit.MAX_PER_ADDRESS)))
    with Flask(__name__).test_request_context("/"), get_session() as db:
        assert login_limit.login_blocked(db, "anna")
