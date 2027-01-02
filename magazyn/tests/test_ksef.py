"""Faktury TIP-TOP z KSeF jako dostawa: logowanie, odczyt XML, lista i przyjecie."""

from __future__ import annotations

import base64
import re
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from magazyn.db import get_session
from magazyn.domain.invoice_import import _parse_ksef_text, import_invoice_rows, invoice_key
from magazyn.domain.ksef_invoice import parse_ksef_xml
from magazyn.ksef_api import KsefClient, KsefError, client as ksef_client
from magazyn.models.products import Product, ProductSize, PurchaseBatch
from magazyn.services import ksef_deliveries

NUMBER = "FS 2026/05/000415"
KSEF_NUMBER = "5992999304-20260512-0123456789AB-12"
LINES = [
    ("Smycz dla psa z amortyzatorem Truelove Adventure czarny> L", "TL-SM-advent-L-CZA",
     "6971818794228", "3", "200.49"),
    ("Kapok dla psa Truelove Dive liliowy> M (69-81 cm)", "TL-KAP-DIVE-M-LIL",
     "6976128188422", "1", "165.11"),
    ("Kamizelka chłodząca dla psa Truelove żółta> XXL", "TL-KA-CHL-XXL-ZOL",
     "6970117172058", "1.000", "134.33"),
]


def line_xml(name, sku, gtin, quantity, gross, unit="szt", extra=""):
    def tag(key, value):
        return f"<{key}>{value}</{key}>" if value else ""

    return (
        "<FaWiersz><NrWierszaFa>1</NrWierszaFa>"
        + tag("P_7", name.replace(">", "&gt;")) + tag("Indeks", sku) + tag("GTIN", gtin)
        + tag("P_8A", unit) + tag("P_8B", quantity) + tag("P_11A", gross) + extra
        + "</FaWiersz>"
    )


def invoice_xml(lines=None, total="499.93", currency="PLN", kind="VAT"):
    body = "".join(lines if lines is not None else [line_xml(*line) for line in LINES])
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
<Podmiot1><DaneIdentyfikacyjne><NIP>5992999304</NIP><Nazwa>TIP-TOP Agnieszka Pawlicka</Nazwa>
</DaneIdentyfikacyjne></Podmiot1>
<Fa><KodWaluty>{currency}</KodWaluty><P_1>2026-05-12</P_1><P_2>{NUMBER}</P_2>
<P_15>{total}</P_15><RodzajFaktury>{kind}</RodzajFaktury>{body}</Fa></Faktura>""".encode()


# --- odczyt XML ---------------------------------------------------------------


def test_xml_daje_te_same_wiersze_co_wydruk_pdf():
    printed = _parse_ksef_text("""
Pozycje
1 Smycz dla psa z amortyzatorem Truelove
Adventure czarny> L74.25 3 szt 7.42 23% 200.49
2 Kapok dla psa Truelove Dive liliowy> M (69-81
cm)194.25 1 szt 29.14 23% 165.11
3 Kamizelka chłodząca dla psa Truelove żółta>
XXL149.25 1 szt 14.92 23% 134.33
Lp. GTIN Indeks
1 6971818794228 TL-SM-advent-L-CZA
2 6976128188422 TL-KAP-DIVE-M-LIL
3 6970117172058 TL-KA-CHL-XXL-ZOL
""").to_dict(orient="records")
    invoice = parse_ksef_xml(invoice_xml())
    assert [{k: v for k, v in row.items() if k != "uwaga"} for row in invoice.rows] == printed
    assert (invoice.number, invoice.supplier) == (NUMBER, "TIP-TOP Agnieszka Pawlicka")
    assert invoice.other_lines == [] and not any(row["uwaga"] for row in invoice.rows)


def test_linie_bez_towaru_sa_wypisane_osobno():
    invoice = parse_ksef_xml(invoice_xml([
        line_xml("Transport", "", "", "1", "20.00", unit="usł"),
        line_xml("Taśma", "T-1", "6971818794228", "1.5", "10.00", unit="m"),
        line_xml(*LINES[0]),
    ]))
    assert len(invoice.rows) == 1
    assert invoice.other_lines == ["Transport, 1 usł, 20.00 zł", "Taśma, 1.5 m, 10.00 zł"]


def test_cena_netto_brak_ceny_i_gtin_14():
    net = "<P_11>100.00</P_11><P_12>23</P_12>"
    rows = parse_ksef_xml(invoice_xml([
        line_xml("Smycz", "S-1", "06971818794228", "2", "", extra=net),
        line_xml("Smycz", "", "", "1", ""),
    ])).rows
    assert (rows[0]["Cena"], rows[0]["Barcode"]) == (61.5, "6971818794228")
    assert rows[1]["uwaga"] == "Brak ceny na fakturze, wpisz ją"


@pytest.mark.parametrize("data, reason", [
    (invoice_xml(currency="EUR"), "EUR"),
    (invoice_xml(kind="KOR"), "korekta"),
    (b"<html>", "nieczytelny"),
    (b"<!DOCTYPE x><x/>", "DOCTYPE"),
    (b"<Inne/>", "FA"),
])
def test_dokument_ktory_nie_jest_dostawa(data, reason):
    with pytest.raises(ValueError, match=reason):
        parse_ksef_xml(data)


# --- klient -------------------------------------------------------------------


class Response:
    def __init__(self, body=None, status=200, headers=None, content=b""):
        self.body, self.status_code, self.headers = body, status, headers or {}
        self.content, self.ok = content, status < 400

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def certificate(key, usage, days=1):
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ksef")])
    signed = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - timedelta(days=9)).not_valid_after(now + timedelta(days=days))
        .sign(key, hashes.SHA256())
    )
    der = signed.public_bytes(serialization.Encoding.DER)
    return {"certificate": base64.b64encode(der).decode(), "publicKeyId": f"{usage}{days}",
            "usage": [usage]}


@pytest.fixture
def server(monkeypatch, key):
    """Udawany KSeF. ``answers`` pozwala podmienic odpowiedz dla sciezki."""
    calls, statuses = [], [100, 200]
    answers = {
        "/security/public-key-certificates": Response([
            certificate(key, "SymmetricKeyEncryption"),
            certificate(key, "KsefTokenEncryption", days=-1),
            certificate(key, "KsefTokenEncryption"),
        ]),
        "/auth/challenge": Response({"challenge": "C", "timestampMs": 1700}),
        "/auth/ksef-token": Response(
            {"referenceNumber": "REF", "authenticationToken": {"token": "OP"}}, 202),
        "/auth/token/redeem": Response({"accessToken": {"token": "ACCESS"}}),
        "/invoices/query/metadata": Response({"invoices": [{
            "ksefNumber": KSEF_NUMBER, "invoiceNumber": NUMBER, "issueDate": "2026-05-12",
            "seller": {"nip": "5992999304", "name": "TIP-TOP"}, "grossAmount": 499.93}]}),
        f"/invoices/ksef/{KSEF_NUMBER}": Response(content=invoice_xml()),
    }

    def request(method, url, headers, timeout, **kwargs):
        path = url.removeprefix(ksef_client.API_URL)
        calls.append((method, path, headers.get("Authorization"), kwargs))
        if path == "/auth/REF" and path not in answers:
            return Response({"status": {"code": statuses.pop(0), "description": "x"}})
        answer = answers[path]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(ksef_client.requests, "request", request)
    monkeypatch.setattr(ksef_client.time, "sleep", lambda _seconds: None)
    return type("Server", (), {"calls": calls, "answers": answers})


def test_logowanie_szyfruje_token_waznym_kluczem(server, key):
    client = KsefClient("TAJNY", "1234567890")
    assert client.purchase_invoices("5992999304", datetime(2026, 5, 1, tzinfo=timezone.utc))
    sent = {path: (bearer, kwargs) for _method, path, bearer, kwargs in server.calls}
    login = sent["/auth/ksef-token"][1]["json"]
    sha256 = hashes.SHA256()
    plain = key.decrypt(
        base64.b64decode(login["encryptedToken"]), padding.OAEP(padding.MGF1(sha256), sha256, None)
    )
    assert plain == b"TAJNY|1700"
    assert login["publicKeyId"] == "KsefTokenEncryption1"
    assert login["contextIdentifier"] == {"type": "Nip", "value": "1234567890"}
    assert sent["/auth/REF"][0] == sent["/auth/token/redeem"][0] == "Bearer OP"
    bearer, query = sent["/invoices/query/metadata"]
    assert bearer == "Bearer ACCESS"
    assert query["json"]["subjectType"] == "Subject2"
    assert query["json"]["dateRange"]["from"] == "2026-05-01T00:00:00+00:00"


@pytest.mark.parametrize("path, answer, message", [
    ("/auth/REF", Response({"status": {"code": 450, "description": "Zły token"}}), "Zły token"),
    ("/invoices/query/metadata", Response(status=429, headers={"Retry-After": "600"}), "za 11 min"),
    ("/invoices/query/metadata", Response(status=403), "odmówił dostępu"),
    ("/auth/challenge", ksef_client.requests.ConnectionError("TAJNY"), "Brak połączenia"),
    ("/auth/challenge", Response(status=500), "błąd 500"),
    ("/invoices/query/metadata", Response({"exception": {"exceptionDetailList": [
        {"exceptionDescription": "Zły zakres"}]}}, 400), "Zły zakres"),
])
def test_bledy_ksef_maja_zrozumialy_opis(server, path, answer, message):
    server.answers[path] = answer
    with pytest.raises(KsefError, match=message) as caught:
        KsefClient("TAJNY", "1").purchase_invoices("2", datetime.now(timezone.utc))
    assert "TAJNY" not in str(caught.value)


# --- ekran --------------------------------------------------------------------


@pytest.fixture
def shop(client, login, server, monkeypatch):
    client_for_shop = KsefClient("T", "1")
    client_for_shop._access_token = "ACCESS"
    monkeypatch.setattr(KsefClient, "from_settings", lambda: client_for_shop)
    with get_session() as db:
        for name, _sku, ean, *_rest in LINES:
            product = Product(category="Smycz", brand="Truelove", series=name[:9], color="Czarny")
            product.sizes = [ProductSize(size="L", quantity=0, barcode=ean)]
            db.add(product)
    return client


def _form(page: str) -> dict:
    """Pola podgladu tak, jak wysylaja je przegladarki."""
    form = dict(re.findall(r'name="((?:name|color|size|quantity|price|barcode)_\d+)" value="([^"]*)"', page))
    form["review"] = re.search(r'name="review" value="(\w+)"', page).group(1)
    for index, checkbox in enumerate(re.findall(r'<input type="checkbox" name="accept_\d+"[^>]*>', page)):
        if "checked" in checkbox:
            form[f"accept_{index}"] = "on"
    for index, size_id in enumerate(re.findall(r"productSelector\('(\d*)'", page)):
        form[f"ps_id_{index}"] = size_id
    return form


def _open(client) -> str:
    return client.post(f"/deliveries/ksef/{KSEF_NUMBER}").get_data(as_text=True)


def _stock() -> list[int]:
    with get_session() as db:
        return [size.quantity for size in db.query(ProductSize).order_by(ProductSize.id)]


def test_przyjecie_faktury_i_zniknięcie_z_listy(shop):
    page = shop.get("/deliveries/ksef").get_data(as_text=True)
    assert NUMBER in page and "499.93 zł" in page
    review = _open(shop)
    assert "Suma pozycji zgadza się z fakturą" in review
    assert _stock() == [0, 0, 0]

    shop.post("/confirm_invoice", data=_form(review))
    assert _stock() == [3, 1, 1]
    with get_session() as db:
        assert {batch.invoice_number for batch in db.query(PurchaseBatch)} == {NUMBER}
    page = shop.get("/deliveries/ksef").get_data(as_text=True)
    assert "Nie ma nowych faktur" in page and NUMBER not in page
    assert "przyjęta" in shop.get("/deliveries/ksef?all=1").get_data(as_text=True)


def test_faktura_przyjeta_z_pdf_nie_wejdzie_drugi_raz(shop):
    # PDF z programu TIP-TOP: numer bez "FS", inna data i cena zaokraglona inaczej.
    rows = [{"Nazwa": "x", "Ilość": 3, "Cena": 66.80, "Barcode": LINES[0][2]}]
    import_invoice_rows(rows, "2026/05/000415", "TIP-TOP Agnieszka Pawlicka", "2026-05-10")
    assert "Nie ma nowych faktur" in shop.get("/deliveries/ksef").get_data(as_text=True)
    answer = shop.post("/confirm_invoice", data=_form(_open(shop)), follow_redirects=True)
    assert "Pominięto pozycje zapisane wcześniej z tej faktury: 1" in answer.get_data(as_text=True)
    # Brakujace pozycje wchodza, a zapisana wczesniej nie.
    assert _stock() == [3, 1, 1]


def test_ten_sam_numer_od_innego_dostawcy_to_inna_faktura(shop):
    rows = [{"Nazwa": "x", "Ilość": 1, "Cena": 5, "Barcode": LINES[0][2]}]
    import_invoice_rows(rows, "FV 1/2026", "TIP-TOP Agnieszka", "2026-05-10")
    import_invoice_rows(rows, "FV 1/2026", "Inna Hurtownia", "2026-05-10")
    assert _stock()[0] == 2


def test_dwie_linie_tego_samego_produktu_wchodza_obie(shop, server):
    server.answers[f"/invoices/ksef/{KSEF_NUMBER}"] = Response(
        content=invoice_xml([line_xml(*LINES[0]), line_xml(*LINES[0])], total="400.98"))
    form = _form(_open(shop))
    form["ps_id_1"] = ""  # druga linia trafia do produktu po EAN, a nie z wyboru
    shop.post("/confirm_invoice", data=form)
    assert _stock()[0] == 6


def test_watpliwe_linie_sa_widoczne_i_odznaczone(shop, server):
    server.answers[f"/invoices/ksef/{KSEF_NUMBER}"] = Response(content=invoice_xml([
        line_xml(*LINES[0]),
        line_xml("Katalog produktów", "", "", "1", "15.00"),
        line_xml("Transport", "", "", "1", "20.00", unit="usł"),
    ], total="235.49"))
    review = _open(shop)
    assert "Te linie faktury nie wejdą na stan" in review and "Transport, 1 usł, 20.00 zł" in review
    assert "Brak EAN na fakturze" in review and "Sprawdź różnicę" in review
    form = _form(review)
    assert "accept_0" in form and "accept_1" not in form


def test_zly_ean_zatrzymuje_zapis_zamiast_gubic_linie(shop):
    form = _form(_open(shop)) | {"barcode_1": "123", "ps_id_1": ""}
    del form["accept_2"]
    page = shop.post("/confirm_invoice", data=form).get_data(as_text=True)
    assert "pozycja 2" in page and _stock() == [0, 0, 0]
    kept = _form(page)
    assert kept["barcode_1"] == "123" and kept["ps_id_1"] == "" and "accept_2" not in kept


def test_formularz_z_innej_karty_nic_nie_zapisuje(shop):
    first = _form(_open(shop))
    _open(shop)
    answer = shop.post("/confirm_invoice", data=first, follow_redirects=True)
    assert "Nic nie zapisano" in answer.get_data(as_text=True)
    assert _stock() == [0, 0, 0]


def test_pominieta_faktura_znika_i_wraca(shop):
    shop.post(f"/deliveries/ksef/{KSEF_NUMBER}/skip")
    assert NUMBER not in shop.get("/deliveries/ksef").get_data(as_text=True)
    assert "pominięta" in shop.get("/deliveries/ksef?all=1").get_data(as_text=True)
    shop.post(f"/deliveries/ksef/{KSEF_NUMBER}/restore")
    assert NUMBER in shop.get("/deliveries/ksef").get_data(as_text=True)


def test_lista_z_pamieci_i_przy_awarii_ksef(shop, server, monkeypatch):
    shop.get("/deliveries/ksef")
    asked = len(server.calls)
    shop.get("/deliveries/ksef")
    assert len(server.calls) == asked

    monkeypatch.setattr(ksef_deliveries, "REFRESH_AFTER", timedelta(0))
    server.answers["/invoices/query/metadata"] = Response(status=429)
    page = shop.get("/deliveries/ksef").get_data(as_text=True)
    assert "Limit zapytań" in page and NUMBER in page


def test_bez_tokenu_ekran_mowi_co_zrobic(client, login):
    page = client.get("/deliveries/ksef").get_data(as_text=True)
    assert "Wpisz token KSeF i NIP firmy w ustawieniach" in page
    answer = client.post(f"/deliveries/ksef/{KSEF_NUMBER}", follow_redirects=True)
    assert "Nie można otworzyć faktury" in answer.get_data(as_text=True)


@pytest.mark.parametrize("first, second, same", [
    ("FS 2026/05/000415", "2026/05/000415", True),
    ("FV/9", "fv / 9", True),
    ("2026/05/000415", "2026/05/000416", False),
    ("FV", "FS", False),
])
def test_porownanie_numerow(first, second, same):
    assert (invoice_key(first) == invoice_key(second)) is same
