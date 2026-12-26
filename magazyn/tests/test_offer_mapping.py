"""Stan schodzi po potwierdzonej ofercie albo zgodnym kodzie, nigdy po tytule."""

import json

import pytest

from magazyn.db import get_session
from magazyn.domain import offer_mapping
from magazyn.domain.inventory import ensure_fulfilled_order_sale
from magazyn.domain.product_codes import CodeConflictError, add_code, find_size_by_code
from magazyn.models.allegro import AllegroOffer
from magazyn.models.orders import Order, OrderProduct
from magazyn.models.products import Product, ProductSize, Sale
from magazyn.scripts import confirm_offer_mappings
from magazyn.services import offer_catalog
from magazyn.services.invoice_matching import match_invoice_rows
from magazyn.services.order_sync import sync_order_from_data

CODE_M = "6971818795140"
CODE_L = "6970117170856"
FOREIGN = "6974327884633"
TITLE_L = "Szelki dla psa Truelove Tropical L turkusowe"


@pytest.fixture
def messages(app, monkeypatch):
    sent = []
    monkeypatch.setattr("magazyn.notifications.send_messenger", lambda m: sent.append(m) or True)
    monkeypatch.setattr(offer_catalog.time, "sleep", lambda _s: None)
    with app.app_context():
        yield sent


@pytest.fixture
def sizes(messages):
    """Jeden produkt w rozmiarach M i L, po 5 sztuk."""
    with get_session() as db:
        product = Product(category="Szelki", brand="Truelove", series="Tropical", color="Turkusowy")
        db.add(product)
        db.flush()
        result = {}
        for size, code in (("M", CODE_M), ("L", CODE_L)):
            row = ProductSize(product_id=product.id, size=size, quantity=5, stock_value=50, barcode=code)
            db.add(row)
            db.flush()
            result[size] = row.id
        return result


def _offer(offer_id="100", title=TITLE_L, **values):
    with get_session() as db:
        db.add(AllegroOffer(offer_id=offer_id, title=title, price=1, publication_status="ACTIVE", **values))


def _get_offer(offer_id="100"):
    with get_session() as db:
        return db.query(AllegroOffer).filter_by(offer_id=offer_id).one()


def _sync(auction_id="100", name=TITLE_L, order_id="allegro_1", **values):
    item = {"auction_id": auction_id, "name": name, "quantity": 1, "price_brutto": 10, "ean": "", **values}
    with get_session() as db:
        sync_order_from_data(db, {"order_id": order_id, "platform": "allegro", "products": [item]})
    return _item(order_id)


def _item(order_id="allegro_1"):
    with get_session() as db:
        return db.query(OrderProduct).filter_by(order_id=order_id).one()


def _qty(size_id):
    with get_session() as db:
        return db.get(ProductSize, size_id).quantity


def _details(code, product_id="p-1", count=1, quantity=1):
    entry = {
        "quantity": {"value": quantity},
        "product": {
            "id": product_id,
            "parameters": [{"id": "225693", "name": "EAN (GTIN)", "values": [code]}],
        },
    }
    return {"productSet": [entry] * count}


def _serve_catalog(monkeypatch, codes):
    calls = []

    def details(offer_id):
        calls.append(offer_id)
        if offer_id not in codes:
            return {"success": False, "error": "404"}
        return {"success": True, "data": _details(codes[offer_id])}

    monkeypatch.setattr(offer_catalog, "get_offer_details", details)
    return calls


# --- kolejnosc dopasowania ---------------------------------------------------


def test_sam_tytul_nie_zdejmuje_stanu(sizes, messages):
    """Tytul pasuje do L i oferta ma powiazanie z tytulu, ale nic go nie potwierdza."""
    _offer(product_size_id=sizes["L"], mapping_source="title")
    item = _sync()
    assert (item.product_size_id, item.match_source) == (None, "unresolved")
    assert "DO WYJASNIENIA" in messages[0]
    ensure_fulfilled_order_sale("allegro_1")
    assert (_qty(sizes["M"]), _qty(sizes["L"])) == (5, 5)
    assert "STAN NIE ZDJETY" in messages[1]


def test_potwierdzona_oferta_wygrywa_z_kodem_i_tytulem(sizes, messages):
    _offer(
        title="Szelki dla psa Truelove Tropical M turkusowe",
        ean=CODE_M,
        product_size_id=sizes["L"],
        mapping_source="manual",
        mapping_confirmed_at="2026-12-26",
    )
    item = _sync(sku=f"PS-{sizes['M']}")
    assert (item.product_size_id, item.match_source) == (sizes["L"], "offer")
    ensure_fulfilled_order_sale("allegro_1")
    assert (_qty(sizes["M"]), _qty(sizes["L"])) == (5, 4)
    assert messages == []


def test_sygnatura_wygrywa_z_kodem(sizes):
    _offer(ean=CODE_M)
    item = _sync(sku=f"PS-{sizes['L']}")
    assert (item.product_size_id, item.match_source) == (sizes["L"], "external")


def test_obca_sygnatura_nie_jest_kodem(sizes):
    _offer()
    assert _sync(sku=CODE_L).product_size_id is None
    assert _sync(sku=str(sizes["L"]), order_id="allegro_2").product_size_id is None


def test_kod_z_katalogu_zdejmuje_stan(sizes):
    _offer(ean=CODE_L)
    item = _sync()
    assert (item.product_size_id, item.match_source) == (sizes["L"], "ean")
    ensure_fulfilled_order_sale("allegro_1")
    assert _qty(sizes["L"]) == 4


def test_kod_sprzeczny_z_tytulem_wstrzymuje(sizes):
    _offer(ean=CODE_M)
    assert _sync().match_source == "unresolved"


def test_kod_sprzeczny_z_powiazaniem_wstrzymuje(sizes):
    _offer(ean=CODE_M, product_size_id=sizes["L"])
    assert _sync().match_source == "unresolved"


def test_kod_wspolny_dla_dwoch_rozmiarow_wstrzymuje(sizes):
    """Blossom M i L maja w katalogu ten sam obcy kod."""
    with get_session() as db:
        add_code(db, db.get(ProductSize, sizes["M"]), FOREIGN, source="allegro")
    _offer("1", "Szelki dla psa Truelove Tropical turkusowe", ean=FOREIGN)
    _offer("2", TITLE_L, ean=FOREIGN, product_size_id=sizes["L"])
    assert _sync("1", "Szelki dla psa Truelove Tropical turkusowe").match_source == "unresolved"


def test_nowa_oferta_pobiera_kod_przy_zamowieniu(sizes, monkeypatch):
    calls = _serve_catalog(monkeypatch, {"100": CODE_L})
    assert _sync().product_size_id == sizes["L"]
    assert _get_offer().catalog_product_id == "p-1"
    _sync()
    assert calls == ["100"]


def test_nieudane_pobranie_kodu_nie_jest_ponawiane_co_cykl(sizes, monkeypatch, messages):
    calls = _serve_catalog(monkeypatch, {})
    _sync()
    _sync()
    assert calls == ["100"]
    assert len(messages) == 1


def test_zamowienie_reczne_po_kodzie_dodatkowym(sizes):
    with get_session() as db:
        add_code(db, db.get(ProductSize, sizes["M"]), FOREIGN, source="manual")
    item = _sync("", "Cokolwiek", ean=FOREIGN)
    assert (item.product_size_id, item.match_source) == (sizes["M"], "code")
    assert _sync("", TITLE_L, order_id="manual_2").product_size_id is None


# --- pakowanie ---------------------------------------------------------------


def _legacy_order(size_id, *, name=TITLE_L, edited=False):
    with get_session() as db:
        db.add(Order(order_id="allegro_9", platform="allegro", items_locally_edited=edited))
        db.flush()
        db.add(OrderProduct(order_id="allegro_9", name=name, quantity=1, auction_id="100", product_size_id=size_id))
    ensure_fulfilled_order_sale("allegro_9")


def test_stara_pozycja_dopasowana_z_tytulu_nie_zdejmuje_stanu(sizes, messages):
    _legacy_order(sizes["L"])
    assert _qty(sizes["L"]) == 5
    assert len(messages) == 1


def test_stara_pozycja_idzie_za_potwierdzona_oferta(sizes):
    _offer(product_size_id=sizes["M"], mapping_source="manual", mapping_confirmed_at="x")
    _legacy_order(sizes["L"])
    assert (_qty(sizes["M"]), _qty(sizes["L"])) == (4, 5)
    assert _item("allegro_9").product_size_id == sizes["M"]


def test_dawna_reczna_zamiana_wariantu_zostaje(sizes):
    _legacy_order(sizes["M"], name="Szelki dla psa Truelove Tropical Turkusowy M", edited=True)
    assert _qty(sizes["M"]) == 4


def test_ponowna_synchronizacja_nie_zmienia_rozliczonej_pozycji(sizes):
    _offer(product_size_id=sizes["L"], mapping_source="manual", mapping_confirmed_at="x")
    _sync()
    ensure_fulfilled_order_sale("allegro_1")
    with get_session() as db:
        offer = db.query(AllegroOffer).one()
        assert offer_mapping.confirm_offer(db, offer, db.get(ProductSize, sizes["M"])) == 0
    assert _sync().product_size_id == sizes["L"]


def test_potwierdzenie_nie_przepisuje_historii(sizes):
    _offer()
    with get_session() as db:
        db.add(Order(order_id="allegro_8", platform="allegro"))
        db.flush()
        db.add(OrderProduct(order_id="allegro_8", name=TITLE_L, quantity=1, auction_id="100", product_size_id=sizes["L"]))
    with get_session() as db:
        offer = db.query(AllegroOffer).one()
        assert offer_mapping.confirm_offer(db, offer, db.get(ProductSize, sizes["M"])) == 0
    assert _item("allegro_8").product_size_id == sizes["L"]


# --- kody --------------------------------------------------------------------


def test_kod_nie_moze_wskazywac_dwoch_rozmiarow(sizes):
    with get_session() as db:
        medium, large = db.get(ProductSize, sizes["M"]), db.get(ProductSize, sizes["L"])
        assert add_code(db, medium, FOREIGN, source="manual") is True
        assert add_code(db, medium, FOREIGN, source="manual") is False
        for taken in (FOREIGN, CODE_M):
            with pytest.raises(CodeConflictError):
                add_code(db, large, taken, source="manual")
    with pytest.raises(CodeConflictError):
        with get_session() as db:
            db.get(ProductSize, sizes["L"]).barcode = FOREIGN
    with get_session() as db:
        assert find_size_by_code(db, FOREIGN).id == sizes["M"]


def test_kod_dodatkowy_dziala_w_skanowaniu_remanencie_i_fakturze(sizes, client, login):
    with get_session() as db:
        add_code(db, db.get(ProductSize, sizes["L"]), FOREIGN, source="manual")
    scanned = client.post("/barcode_scan", json={"barcode": FOREIGN})
    assert scanned.get_json()["product_size_id"] == sizes["L"]

    client.post("/stocktake/new")
    counted = client.post("/stocktake/1/barcode_scan", json={"barcode": FOREIGN})
    assert counted.get_json()["success"] is True

    rows, _sizes = match_invoice_rows([{"Barcode": FOREIGN, "Nazwa": "x"}])
    assert (rows[0]["matched_ps_id"], rows[0]["match_type"]) == (sizes["L"], "ean")


def test_kod_upc_i_ean_z_zerem_to_ten_sam_kod(sizes):
    with get_session() as db:
        add_code(db, db.get(ProductSize, sizes["L"]), "695057958239", source="allegro")
        assert find_size_by_code(db, "0695057958239").id == sizes["L"]
        with pytest.raises(CodeConflictError):
            add_code(db, db.get(ProductSize, sizes["M"]), "0695057958239", source="allegro")


def test_dostawa_dopisuje_drugi_kod(sizes, app):
    from magazyn.db import record_purchase

    with get_session() as db:
        product_id = db.get(ProductSize, sizes["L"]).product_id
    record_purchase(product_id, "L", 1, 10, barcode=FOREIGN)
    record_purchase(product_id, "L", 1, 10, barcode=CODE_M)
    with get_session() as db:
        assert find_size_by_code(db, FOREIGN).id == sizes["L"]
        assert find_size_by_code(db, CODE_L).id == sizes["L"]
        assert find_size_by_code(db, CODE_M).id == sizes["M"]


# --- katalog i synchronizacja ofert ------------------------------------------


@pytest.mark.parametrize("details", [{}, _details(CODE_M, count=2), _details(CODE_M, quantity=2)])
def test_zestaw_nie_ma_jednego_kodu(details):
    assert offer_catalog.extract_catalog_data(details).eans == ()


def _sync_offers(monkeypatch, titles):
    from magazyn import allegro_sync
    from magazyn.env_tokens import update_allegro_tokens

    update_allegro_tokens("token", "refresh", 3600, None)
    offers = [{"id": key, "name": name, "sellingMode": {"price": {"amount": "20.00"}}} for key, name in titles.items()]
    monkeypatch.setattr(allegro_sync.allegro_api, "fetch_offers", lambda *a, **k: {"offers": offers, "totalCount": len(offers)})
    allegro_sync.sync_offers()


def test_synchronizacja_nie_rusza_potwierdzonego_powiazania(sizes, monkeypatch):
    _offer(product_size_id=sizes["M"], mapping_source="manual", mapping_confirmed_at="x", ean=FOREIGN)
    _sync_offers(monkeypatch, {"100": TITLE_L})
    offer = _get_offer()
    assert (offer.product_size_id, offer.mapping_source, offer.ean) == (sizes["M"], "manual", FOREIGN)
    assert offer.price == 20


def test_synchronizacja_potwierdza_tylko_zgodny_kod(sizes, monkeypatch):
    _serve_catalog(monkeypatch, {"1": CODE_L, "2": CODE_M, "3": FOREIGN})
    _sync_offers(monkeypatch, {"1": TITLE_L, "2": TITLE_L, "3": TITLE_L})
    confirmed = {key: offer_mapping.is_confirmed(_get_offer(key)) for key in "123"}
    assert confirmed == {"1": True, "2": False, "3": False}
    assert _get_offer("3").ean == FOREIGN


def test_synchronizacja_zamyka_usuniete_oferty_wstrzymane(sizes, monkeypatch):
    from magazyn import allegro_sync
    from magazyn.env_tokens import update_allegro_tokens

    _offer("1", product_size_id=sizes["L"])
    _offer("2", product_size_id=sizes["L"])
    with get_session() as db:
        db.query(AllegroOffer).update({"publication_status": "INACTIVE"})
    update_allegro_tokens("token", "refresh", 3600, None)
    listed = {"id": "1", "name": TITLE_L, "publication": {"status": "INACTIVE"}}
    monkeypatch.setattr(allegro_sync.allegro_api, "fetch_offers", lambda *a, **k: {"offers": [listed], "totalCount": 1})
    allegro_sync.sync_offers()
    assert _get_offer("1").publication_status == "INACTIVE"
    assert _get_offer("2").publication_status == "ENDED"
    assert _get_offer("2").product_size_id == sizes["L"]


def test_zmiana_kodu_cofa_potwierdzenie_z_kodu(sizes, monkeypatch):
    _offer(ean=CODE_L, product_size_id=sizes["L"], mapping_source="ean", mapping_confirmed_at="x")
    _serve_catalog(monkeypatch, {"100": CODE_M})
    offer_catalog.refresh_offers_catalog()
    assert not offer_mapping.is_confirmed(_get_offer())


# --- ekran -------------------------------------------------------------------


def test_ekran_dzieli_oferty_i_pozwala_potwierdzic(sizes, client, login):
    _offer("1", ean=CODE_M, product_size_id=sizes["L"])
    _offer("2", "Zupelnie nieznana rzecz", ean=FOREIGN)
    _offer("3", product_size_id=sizes["L"])
    _offer("4", product_size_id=sizes["L"], mapping_confirmed_at="x", mapping_source="manual")
    _offer("5", product_size_id=sizes["L"])
    with get_session() as db:
        db.query(AllegroOffer).filter_by(offer_id="5").one().publication_status = "INACTIVE"
    _sync("2", "Zupelnie nieznana rzecz")
    page = client.get("/allegro/mapping").get_data(as_text=True)
    assert "Wszystkie: 3" in page
    for label in ("Sprzeczne: 1", "Bez powiązania: 1", "Niepotwierdzone: 1", "Wstrzymane: 1", "Pozycje zamówień do wyjaśnienia (1)"):
        assert label in page

    response = client.post(
        "/allegro/mapping/2/confirm",
        data={"product_size_id": f"{sizes['M']} | Szelki", "learn_code": "1"},
        follow_redirects=True,
    )
    assert "Potwierdzono" in response.get_data(as_text=True)
    assert offer_mapping.is_confirmed(_get_offer("2"))
    assert (_item().product_size_id, _item().match_source) == (sizes["M"], "offer")
    with get_session() as db:
        assert find_size_by_code(db, FOREIGN).id == sizes["M"]


def test_ekran_nie_dopisuje_kodu_wspolnego(sizes, client, login):
    _offer("1", ean=FOREIGN)
    _offer("2", ean=FOREIGN)
    response = client.post(
        "/allegro/mapping/1/confirm",
        data={"product_size_id": sizes["M"], "learn_code": "1"},
        follow_redirects=True,
    )
    assert "nie dopisano" in response.get_data(as_text=True)
    assert offer_mapping.is_confirmed(_get_offer("1"))
    with get_session() as db:
        assert find_size_by_code(db, FOREIGN) is None


def test_kod_dwoch_ofert_tego_samego_rozmiaru_mozna_dopisac(sizes, client, login):
    _offer("1", ean=FOREIGN, product_size_id=sizes["L"])
    _offer("2", ean=FOREIGN, product_size_id=sizes["L"])
    client.post("/allegro/mapping/1/confirm", data={"product_size_id": sizes["L"], "learn_code": "1"})
    with get_session() as db:
        assert find_size_by_code(db, FOREIGN).id == sizes["L"]


def test_ekran_wymaga_wyboru_rozmiaru(sizes, client, login):
    _offer()
    client.post("/allegro/mapping/100/confirm", data={"product_size_id": "bzdura"})
    assert not offer_mapping.is_confirmed(_get_offer())


def test_pozycja_oznaczona_jako_wyjasniona_nie_wraca(sizes, client, login):
    _sync()
    ensure_fulfilled_order_sale("allegro_1")
    client.post(f"/allegro/mapping/items/{_item().id}/reviewed")
    assert _sync().match_source == "reviewed"
    assert "Pozycje zamówień do wyjaśnienia" not in client.get("/allegro/mapping").get_data(as_text=True)


def test_przypisanie_rozmiaru_do_pozycji(sizes, client, login):
    _sync("", "Bez kodu")
    client.post(f"/allegro/mapping/items/{_item().id}/assign", data={"product_size_id": sizes["M"]})
    ensure_fulfilled_order_sale("allegro_1")
    assert _qty(sizes["M"]) == 4


def test_kody_na_stronie_produktu(sizes, client, login):
    url = f"/products/sizes/{sizes['M']}/codes"
    assert FOREIGN in client.post(url, data={"code": FOREIGN}, follow_redirects=True).get_data(as_text=True)
    page = client.post(url, data={"code": CODE_L}, follow_redirects=True).get_data(as_text=True)
    assert "już przypisany do innego rozmiaru" in page
    client.post("/products/codes/1/delete")
    with get_session() as db:
        assert find_size_by_code(db, FOREIGN) is None


# --- skrypt ------------------------------------------------------------------


def test_skrypt_probny_nic_nie_zapisuje(sizes, tmp_path, capsys, app, monkeypatch):
    from magazyn import db as db_module

    _offer("1", ean=None, product_size_id=sizes["L"])
    _offer("2", ean=None, product_size_id=sizes["L"])
    _offer("3", "Zupelnie nieznana rzecz")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"1": _details(CODE_L), "2": _details(CODE_M), "3": _details(FOREIGN)}))
    path = db_module.engine.url.database

    assert confirm_offer_mappings.main(["--db", path, "--catalog-file", str(catalog)]) == 0
    output = capsys.readouterr().out
    assert "PROBA" in output and "Potwierdzone automatycznie: 1" in output
    assert "[conflict] 2" in output and "[unlinked] 3" in output
    assert _get_offer("1").mapping_confirmed_at is None and _get_offer("1").ean is None

    confirm_offer_mappings.main(["--db", path, "--catalog-file", str(catalog), "--apply"])
    assert offer_mapping.is_confirmed(_get_offer("1"))
    assert not offer_mapping.is_confirmed(_get_offer("2"))
    with get_session() as db:
        assert db.query(Sale).count() == 0
