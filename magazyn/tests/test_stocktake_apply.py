"""Testy zatwierdzania remanentu: co zmienia stany, a czego nie wolno ruszyc."""

import pytest

from magazyn.db import get_session
from magazyn.models.printing import ScanLog
from magazyn.models.products import Product, ProductSize
from magazyn.models.stocktakes import Stocktake, StocktakeItem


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
    assert "nie mozna zastosowac" in resp.get_data(as_text=True)
    assert (_qty(ps), _status(st_id)) == (4, "finished")
