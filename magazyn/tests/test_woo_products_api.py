"""Produkty i warianty w sklepie: co wysylamy i jak wychodzimy z bledow."""

from __future__ import annotations

import pytest
import requests

from magazyn.woocommerce_api import attributes
from magazyn.woocommerce_api.client import WooClient, WooClientError
from magazyn.woocommerce_api.products import (
    create_or_update_variable_product,
    find_product_by_ean,
    upsert_variation,
)

PRODUCTS = "wp-json/wc/v3/products"


class FakeWoo(WooClient):
    """Klient z przygotowanymi odpowiedziami; wyjatek na liscie jest rzucany."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def request(self, method, path, *, params=None, json=None):
        self.calls.append((method, path.removeprefix(PRODUCTS), json if json else params))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _error(status, message="blad", **payload):
    return WooClientError(message, status_code=status, payload=payload)


@pytest.fixture(autouse=True)
def _attribute_ids(monkeypatch):
    monkeypatch.setattr(
        attributes, "ensure_attribute", lambda client, name: {"Kolor": 1, "Rozmiar": 2}[name]
    )


def _product(client, woo_product_id=7, **changes):
    values = {"name": "Szelki", "description_html": "", "attributes": [], **changes}
    return create_or_update_variable_product(client, woo_product_id=woo_product_id, **values)


def _variation(client, **changes):
    values = {
        "variation_id": 5, "sku": "690", "regular_price": "99.00", "stock_quantity": 3,
        "size": "M", "color": "Czarny", **changes,
    }
    return upsert_variation(client, 7, **values)


def test_szukanie_po_ean():
    assert find_product_by_ean(FakeWoo(), "") is None
    assert find_product_by_ean(FakeWoo([{"id": 1}]), "690") == {"id": 1}
    found = find_product_by_ean(
        FakeWoo([], [{"id": 1, "sku": "x", "variations": [3, 4]}], {"sku": "y"}, {"sku": "690"}),
        "690",
    )
    assert (found["id"], found["_matched_variation"]) == (1, {"sku": "690"})
    assert find_product_by_ean(FakeWoo([], [{"id": 1, "sku": "690"}]), "690")["id"] == 1
    assert find_product_by_ean(FakeWoo([], []), "690") is None


def test_pusty_opis_nie_kasuje_opisu_w_sklepie():
    client = FakeWoo({"id": 7})
    _product(client, category_ids=[4, 0], image_ids=[9], image_urls=["https://x/a.jpg", ""])
    method, path, payload = client.calls[0]
    assert (method, path) == ("PUT", "/7")
    assert "description" not in payload and "short_description" not in payload
    assert payload["categories"] == [{"id": 4}]
    assert payload["images"] == [{"id": 9}, {"src": "https://x/a.jpg"}]


def test_opis_i_skrot():
    client = FakeWoo({}, {}, {}, {})
    _product(client, None, description_html="<p>Dobre  szelki</p>")
    _product(client, None, description_html=f"<p>{'a' * 300}</p>")
    _product(client, None, description_html="<p>x</p>", short_description="Skrot")
    _product(client, None)
    short = [call[2]["short_description"] for call in client.calls]
    assert short[0] == "Dobre szelki"
    assert len(short[1]) == 160
    assert short[2:] == ["Skrot", ""]
    assert {call[:2] for call in client.calls} == {("POST", "")}


@pytest.mark.parametrize("product_id, method", [(7, "PUT"), (None, "POST")])
def test_odrzucone_zdjecie_nie_blokuje_produktu(product_id, method):
    client = FakeWoo(_error(400, "invalid image"), {"id": 7})
    assert _product(client, product_id, image_ids=[9]) == {"id": 7}
    assert [call[0] for call in client.calls] == [method, method]
    assert "images" not in client.calls[1][2]


def test_inny_blad_produktu_wychodzi_na_zewnatrz():
    with pytest.raises(WooClientError):
        _product(FakeWoo(_error(500)), image_ids=[9])


def test_aktualizacja_wariantu():
    client = FakeWoo({"id": 5})
    _variation(client, stock_quantity=-2, regular_price=None, image_id=9)
    method, path, payload = client.calls[0]
    assert (method, path) == ("PUT", "/7/variations/5")
    assert payload["stock_quantity"] == 0
    # Brak ceny w magazynie nie moze wyzerowac ceny w sklepie.
    assert "regular_price" not in payload
    assert payload["attributes"] == [{"id": 1, "option": "Czarny"}, {"id": 2, "option": "M"}]
    assert payload["image"] == {"id": 9}


def test_wariant_bez_atrybutu_globalnego(monkeypatch):
    monkeypatch.setattr(attributes, "ensure_attribute", lambda client, name: None)
    client = FakeWoo({})
    _variation(client, variation_id=None)
    assert client.calls[0][2]["attributes"] == [
        {"name": "Kolor", "option": "Czarny"}, {"name": "Rozmiar", "option": "M"}
    ]


def test_skasowany_wariant_powstaje_od_nowa():
    client = FakeWoo(_error(404), {"id": 8})
    assert _variation(client) == {"id": 8}
    assert [call[:2] for call in client.calls] == [
        ("PUT", "/7/variations/5"), ("POST", "/7/variations")
    ]
    with pytest.raises(WooClientError):
        _variation(FakeWoo(_error(500)))



def test_zajete_sku_aktualizuje_istniejacy_wariant():
    client = FakeWoo(_error(400, "product_invalid_sku", data={"resource_id": 11}), {"id": 11})
    assert _variation(client, variation_id=None) == {"id": 11}
    assert client.calls[1][:2] == ("PUT", "/7/variations/11")


def test_sku_pod_innym_produktem_jest_zwalniane():
    client = FakeWoo(
        _error(400, "product_invalid_sku", data={"resource_id": 11}), _error(404), {"parent_id": 3}, {}, {"id": 12}
    )
    assert _variation(client, variation_id=None) == {"id": 12}
    assert client.calls[3] == ("PUT", "/3/variations/11", {"sku": ""})
    assert client.calls[4][:2] == ("POST", "/7/variations")


def test_klient_woo(monkeypatch):
    sent = []
    answers = []

    def request(method, url, **kwargs):
        sent.append((method, url, kwargs["auth"]))
        return answers.pop(0)

    def answer(status, body):
        response = requests.Response()
        response.status_code = status
        response._content = body
        return response

    monkeypatch.setattr(requests, "request", request)
    client = WooClient("https://sklep.test", "klucz", "sekret")
    answers.extend([answer(200, b'{"id": 1}'), answer(204, b""), answer(400, b'{"code": "x"}'),
                    answer(502, b"<html>")])
    assert client.get("/wp-json/a") == {"id": 1}
    assert client.put("wp-json/a", json={}) is None
    with pytest.raises(WooClientError) as rejected:
        client.post("wp-json/a", json={})
    assert (rejected.value.status_code, rejected.value.payload) == (400, {"code": "x"})
    with pytest.raises(WooClientError) as broken:
        client.get("wp-json/a")
    assert broken.value.payload == "<html>"
    assert sent[0] == ("GET", "https://sklep.test/wp-json/a", ("klucz", "sekret"))
