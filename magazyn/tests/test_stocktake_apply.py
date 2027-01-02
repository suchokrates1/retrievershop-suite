"""Testy zatwierdzania remanentu: co zmienia stany, a czego nie wolno ruszyc."""

from decimal import Decimal

import pytest

from magazyn.blueprints.stocktake import _build_pdf_html
from magazyn.db import get_session
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.models.printing import ScanLog
from magazyn.models.products import Product, ProductSize, PurchaseBatch
from magazyn.models.stocktakes import Stocktake, StocktakeItem
from magazyn.services import stocktake as stocktake_service


@pytest.fixture
def api(client, app):
    with client.session_transaction() as sess:
        sess["username"] = "tester"
    with app.app_context():
        yield client


def _product(barcode, quantity, category="Smycz", value=None):
    with get_session() as db:
        product = Product(category=category, brand="Truelove", series="Seria", color="Czarny")
        db.add(product)
        db.flush()
        ps = ProductSize(
            product_id=product.id,
            size="M",
            quantity=quantity,
            barcode=barcode,
            stock_value=quantity * 10 if value is None else value,
        )
        db.add(ps)
        db.flush()
        return ps.id


def _start(api):
    api.post("/stocktake/new")
    with get_session() as db:
        return db.query(Stocktake).filter_by(status="in_progress").one().id


def _scan(api, st_id, barcode, times=1):
    for _ in range(times):
        resp = api.post(f"/stocktake/{st_id}/barcode_scan", json={"barcode": barcode})
    return resp


def _finish(api, st_id):
    return api.post(f"/stocktake/{st_id}/finish", json={})


def _apply(api, st_id, complete=()):
    return api.post(f"/stocktake/{st_id}/apply", data={"complete": list(complete)})


def _qty(ps_id):
    with get_session() as db:
        return db.get(ProductSize, ps_id).quantity


def _change_qty(ps_id, delta):
    with get_session() as db:
        db.get(ProductSize, ps_id).quantity += delta


def _status(st_id):
    with get_session() as db:
        return db.get(Stocktake, st_id).status


def test_nieskanowane_nie_sa_zerowane_bez_wskazania_kategorii(api):
    scanned = _product("111100001", 5)
    untouched = _product("111100002", 4)
    st = _start(api)
    _scan(api, st, "111100001", 3)
    _finish(api, st)
    _apply(api, st)
    assert (_qty(scanned), _qty(untouched)) == (3, 4)
    assert _status(st) == "applied"


def test_kategoria_policzona_w_calosci_zeruje_tylko_siebie(api):
    leash = _product("111100001", 4, category="Smycz")
    harness = _product("111100002", 7, category="Szelki")
    st = _start(api)
    _finish(api, st)
    _apply(api, st, ["Smycz"])
    assert (_qty(leash), _qty(harness)) == (0, 7)
    with get_session() as db:
        assert db.get(ProductSize, leash).stock_value == 0
        assert "Smycz" in db.get(Stocktake, st).notes


def test_ruchy_po_skanie_zostaja_zachowane(api):
    sold = _product("111100001", 5)
    delivered = _product("111100002", 1)
    st = _start(api)
    _scan(api, st, "111100001", 4)
    _scan(api, st, "111100002", 1)
    _change_qty(sold, -1)
    _change_qty(delivered, 10)
    _finish(api, st)
    _apply(api, st)
    # 5 w systemie, policzone 4, potem sprzedana 1 -> 3
    assert (_qty(sold), _qty(delivered)) == (3, 11)


def test_ruch_miedzy_otwarciem_a_pierwszym_skanem_nie_jest_rozbieznoscia(api):
    ps = _product("111100001", 8)
    st = _start(api)
    _change_qty(ps, -4)
    data = _scan(api, st, "111100001", 4).get_json()
    assert (data["scanned_qty"], data["expected_qty"]) == (4, 4)
    _finish(api, st)
    _apply(api, st)
    assert _qty(ps) == 4


def test_produkt_dodany_po_otwarciu_trafia_do_raportu(api):
    st = _start(api)
    added = _product("111100009", 10, category="Pas samochodowy")
    _finish(api, st)
    assert "111100009" in api.get(f"/stocktake/{st}/report").get_data(as_text=True)
    _apply(api, st, ["Pas samochodowy"])
    assert _qty(added) == 0


def test_sztuka_bez_kodu_dodana_recznie(api):
    counted = _product(None, 3, category="Linka")
    missing = _product(None, 1, category="Linka")
    st = _start(api)
    resp = api.post(f"/stocktake/{st}/manual_add", json={"product_size_id": str(counted)})
    assert resp.get_json()["scanned_qty"] == 1
    _finish(api, st)
    _apply(api, st, ["Linka"])
    assert (_qty(counted), _qty(missing)) == (1, 0)


@pytest.mark.parametrize("value", [None, "", "abc", 99999])
def test_reczne_dodanie_odrzuca_zly_produkt(api, value):
    st = _start(api)
    resp = api.post(f"/stocktake/{st}/manual_add", json={"product_size_id": value})
    assert resp.status_code == 400


def test_nieznany_kod_widoczny_w_raporcie(api):
    st = _start(api)
    _scan(api, st, "70856", 2)
    assert "70856" in api.get(f"/stocktake/{st}/scan").get_data(as_text=True)
    _finish(api, st)
    assert "70856 (2x)" in api.get(f"/stocktake/{st}/report").get_data(as_text=True)


def test_cofanie_idzie_po_kolejnych_skanach(api):
    first = _product("111100001", 5)
    second = _product("111100002", 5)
    st = _start(api)
    _scan(api, st, "111100001")
    _scan(api, st, "111100002")
    _scan(api, st, "111100001")
    api.post(f"/stocktake/{st}/undo")
    api.post(f"/stocktake/{st}/undo")
    with get_session() as db:
        counts = {
            i.product_size_id: i.scanned_qty
            for i in db.query(StocktakeItem).filter_by(stocktake_id=st)
        }
        assert db.query(ScanLog).filter_by(scan_type=f"stocktake:{st}").count() == 1
    assert (counts[first], counts[second]) == (1, 0)


def test_nowy_nie_wraca_po_cichu_do_otwartego(api):
    old = _start(api)
    resp = api.post("/stocktake/new", follow_redirects=True)
    assert "nadal otwarty" in resp.get_data(as_text=True)
    assert _status(old) == "in_progress"

    api.post("/stocktake/new", data={"abandon": old})
    assert _status(old) == "cancelled"
    assert _start_id() != old


def _start_id():
    with get_session() as db:
        return db.query(Stocktake).filter_by(status="in_progress").one().id


def test_porzucony_i_zastosowany_nie_zmieniaja_stanow(api):
    ps = _product("111100001", 5)
    st = _start(api)
    _scan(api, st, "111100001", 2)
    _finish(api, st)
    _apply(api, st)
    assert _qty(ps) == 2
    # Ponowne zamkniecie nie moze otworzyc drogi do drugiej korekty.
    assert _finish(api, st).status_code == 400
    _apply(api, st)
    assert (_qty(ps), _status(st)) == (2, "applied")


def test_remanent_sprzed_dziennika_nie_da_sie_zastosowac(api):
    ps = _product("111100001", 4)
    with get_session() as db:
        st = Stocktake(status="finished")
        db.add(st)
        db.flush()
        db.add(StocktakeItem(stocktake_id=st.id, product_size_id=ps, expected_qty=8, scanned_qty=9))
        st_id = st.id
    resp = api.post(f"/stocktake/{st_id}/apply", follow_redirects=True)
    assert "nie można zastosować" in resp.get_data(as_text=True)
    assert (_qty(ps), _status(st_id)) == (4, "finished")


def _pdf(api, st_id):
    """HTML protokolu, niezaleznie od tego, czy na maszynie jest WeasyPrint."""
    with get_session() as db:
        rows = stocktake_service.protocol_rows(db.get(Stocktake, st_id))
    return {row["barcode"]: row["quantity"] for row in rows}


def _order(order_id, ps_id, status):
    with get_session() as db:
        db.add(Order(order_id=order_id, platform="allegro", date_add=1, payment_done=10))
        db.flush()
        db.add(OrderProduct(order_id=order_id, name="Produkt", quantity=1, product_size_id=ps_id))
        db.add(OrderStatusLog(order_id=order_id, status=status))


def test_protokol_pokazuje_stan_koncowy_bez_zer(api):
    packed = _product("111100001", 1)
    waiting = _product("111100002", 1)
    returned = _product("111100003", 1)
    fewer = _product("111100004", 5)
    unpaid = _product("111100005", 1)
    _product("111100006", 2, category="Szelki")
    _product("111100007", 0)
    lost = _product("111100008", 3, category="Kapok")
    st = _start(api)
    for code in ("111100001", "111100002", "111100003", "111100005"):
        _scan(api, st, code)
    _scan(api, st, "111100004", 3)
    _change_qty(packed, -1)
    _change_qty(returned, 1)
    _order("ord_waiting", waiting, "wydrukowano")
    _order("ord_unpaid", unpaid, "nieoplacone")
    _finish(api, st)
    # Sprzedaz po zakonczeniu nie zmienia protokolu.
    _change_qty(returned, -1)
    _apply(api, st, ["Kapok"])

    assert _pdf(api, st) == {
        "111100003": 2,
        "111100004": 3,
        "111100005": 1,
        "111100006": 2,
    }
    # Stan niespakowanej sztuki zejdzie dopiero przy pakowaniu.
    assert (_qty(waiting), _qty(returned), _qty(fewer), _qty(lost)) == (1, 1, 3, 0)


def test_pdf_dopiero_po_zastosowaniu(api):
    _product("111100001", 1)
    st = _start(api)
    _scan(api, st, "111100001")
    url = f"/stocktake/{st}/pdf"
    assert api.get(url).headers["Location"].endswith(f"/stocktake/{st}/scan")
    _finish(api, st)
    assert api.get(url).headers["Location"].endswith(f"/stocktake/{st}/report")
    assert url not in api.get(f"/stocktake/{st}/report").get_data(as_text=True)
    _apply(api, st)
    assert url in api.get(f"/stocktake/{st}/report").get_data(as_text=True)
    assert url in api.get("/stocktake").get_data(as_text=True)
    resp = api.get(url)
    assert resp.status_code == 200
    assert resp.mimetype in ("application/pdf", "text/html")


def test_protokol_ma_cene_i_wartosc_z_chwili_zakonczenia(api):
    priced = _product("111100001", 3, value=100)
    found = _product("111100002", 0)
    _product("111100003", 1, value=0)
    with get_session() as db:
        size = db.get(ProductSize, found)
        db.add(PurchaseBatch(
            product_id=size.product_id, size=size.size, quantity=1, price=45.5,
            purchase_date="2026-11-17",
        ))
    st = _start(api)
    _scan(api, st, "111100001", 3)
    _scan(api, st, "111100002")
    _finish(api, st)
    # Pozniejsza dostawa po innej cenie nie zmienia protokolu.
    with get_session() as db:
        db.get(ProductSize, priced).stock_value = 999
    _apply(api, st)

    with get_session() as db:
        # Nadwyzka przy stanie 0 wchodzi po cenie ostatniej dostawy, nie za 0 zl.
        assert db.get(ProductSize, found).stock_value == Decimal("45.50")
        rows = stocktake_service.protocol_rows(db.get(Stocktake, st))
    values = {r["barcode"]: (r["unit_cost"], r["value"]) for r in rows}
    assert values == {
        "111100001": (Decimal("33.33"), Decimal("99.99")),
        "111100002": (Decimal("45.50"), Decimal("45.50")),
        "111100003": (None, None),
    }
    html = _build_pdf_html(st, "", "", rows)
    assert "Wartość: 145,49 zł" in html
    assert "1 poz. bez ceny zakupu" in html
