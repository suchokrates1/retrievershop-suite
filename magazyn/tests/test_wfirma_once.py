"""Faktura wFirma powstaje najwyzej raz, takze po przerwanym polaczeniu."""

from __future__ import annotations

import time
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
import requests

from magazyn.db import get_session
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.services.invoice_service import (
    generate_and_send_invoice,
    generate_correction_invoice,
)
from magazyn.services.notification_delivery import DeliveryResult
from magazyn.wfirma_api.client import WFirmaClient, WFirmaError, WFirmaUncertainError

ORDER_ID = "allegro_faktura-1"


class FakeWFirma:
    """Udaje wFirma na poziomie HTTP i liczy utworzone dokumenty."""

    def __init__(self):
        self.documents: list[dict] = []
        self.add_calls = 0
        self.fail_add = None  # "timeout" | "500": dokument powstaje, odpowiedz ginie
        self.find_ignores_conditions = False

    def post(self, url, *, json=None, **_kwargs):
        response = MagicMock(status_code=200, ok=True)
        if url.endswith("invoices/add"):
            self.add_calls += 1
            invoice = dict(json["invoices"][0]["invoice"])
            invoice |= {
                "id": str(900 + len(self.documents)),
                "fullnumber": f"R {len(self.documents) + 1}/2027",
                "total": "199.00",
            }
            self.documents.append(invoice)
            if self.fail_add == "timeout":
                raise requests.ReadTimeout("brak odpowiedzi")
            if self.fail_add == "500":
                response.status_code, response.ok = 500, False
            found = [invoice]
        elif url.endswith("invoices/find"):
            wanted = json["invoices"]["parameters"]["conditions"]["condition"]
            found = [
                doc for doc in self.documents
                if self.find_ignores_conditions or doc.get(wanted["field"]) == wanted["value"]
            ]
        else:
            invoice_id = url.rsplit("/", 1)[1]
            found = [
                doc | {"invoicecontents": {
                    str(i): {"invoicecontent": {"id": int(doc["id"]) * 100 + i, **row["invoicecontent"]}}
                    for i, row in enumerate(doc["invoicecontents"])
                }}
                for doc in self.documents if doc["id"] == invoice_id
            ]
        response.json.return_value = {
            "invoices": {str(i): {"invoice": doc} for i, doc in enumerate(found)},
            "status": {"code": "OK"},
        }
        return response


@pytest.fixture
def wfirma(app, monkeypatch):
    fake = FakeWFirma()
    monkeypatch.setattr("magazyn.wfirma_api.client.requests.post", fake.post)
    monkeypatch.setattr("magazyn.wfirma_api.client.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        WFirmaClient, "from_settings", classmethod(lambda cls: cls("a", "b"))
    )
    monkeypatch.setattr(WFirmaClient, "download", lambda self, action: b"%PDF" + b"x" * 200)
    monkeypatch.setattr(
        "magazyn.allegro_api.invoices.upload_invoice_to_allegro", MagicMock()
    )
    sent = MagicMock(return_value=DeliveryResult(success=True, channel="smtp"))
    monkeypatch.setattr("magazyn.services.email_service.send_invoice_email", sent)
    monkeypatch.setattr("magazyn.services.email_service.send_invoice_correction", sent)
    with get_session() as db:
        order = Order(
            order_id=ORDER_ID,
            external_order_id="faktura-1",
            platform="allegro",
            customer_name="Jan Testowy",
            email="x@allegromail.pl",
            date_add=int(time.time()),
            delivery_package_nr="620000000001",
        )
        order.products = [OrderProduct(name="Szelki", quantity=1, price_brutto=Decimal("199"))]
        db.add(order)
    fake.sent = sent
    return fake


def _order_invoice():
    with get_session() as db:
        return db.get(Order, ORDER_ID).wfirma_invoice_number


@pytest.mark.parametrize("failure", ["timeout", "500"])
def test_przerwane_wystawienie_nie_tworzy_drugiej_faktury(wfirma, failure):
    wfirma.fail_add = failure
    first = generate_and_send_invoice(ORDER_ID)
    assert first["success"] is False
    assert wfirma.add_calls == 1

    wfirma.fail_add = None
    second = generate_and_send_invoice(ORDER_ID)
    assert second["success"] is True
    assert wfirma.add_calls == 1
    assert _order_invoice() == "R 1/2027"


def test_gdy_dokument_nie_powstal_druga_proba_go_wystawia(wfirma):
    wfirma.fail_add = "timeout"
    generate_and_send_invoice(ORDER_ID)
    wfirma.documents.clear()
    wfirma.fail_add = None
    assert generate_and_send_invoice(ORDER_ID)["success"] is True
    assert wfirma.add_calls == 2


def test_niejednoznaczny_wynik_wyszukiwania_nie_wystawia_faktury(wfirma):
    wfirma.fail_add = "timeout"
    generate_and_send_invoice(ORDER_ID)
    wfirma.documents = [{"id": "1", "description": "Zamowienie inne", "type": "bill"}]
    wfirma.find_ignores_conditions = True
    wfirma.fail_add = None
    result = generate_and_send_invoice(ORDER_ID)
    assert result["success"] is False
    assert "Sprawdz w wFirma" in result["errors"][0]
    assert wfirma.add_calls == 1


def test_zwykly_blad_walidacji_nie_zostawia_znacznika(wfirma, monkeypatch):
    bad = MagicMock(status_code=200, ok=True)
    bad.json.return_value = {"status": {"code": "ERROR", "message": "zly NIP"}}
    with monkeypatch.context() as patch:
        patch.setattr("magazyn.wfirma_api.client.requests.post", lambda *a, **k: bad)
        assert "zly NIP" in generate_and_send_invoice(ORDER_ID)["errors"][0]
    find = MagicMock()
    monkeypatch.setattr("magazyn.wfirma_api.invoices.find_document_by_description", find)
    assert generate_and_send_invoice(ORDER_ID)["success"] is True
    find.assert_not_called()


def test_numer_faktury_zapisany_mimo_awarii_po_wystawieniu(wfirma, monkeypatch):
    class Killed(BaseException):
        """Restart kontenera w trakcie pobierania PDF."""

    def die(self, action):
        raise Killed

    monkeypatch.setattr(WFirmaClient, "download", die)
    with pytest.raises(Killed):
        generate_and_send_invoice(ORDER_ID)
    assert _order_invoice() == "R 1/2027"


def test_przerwana_korekta_nie_tworzy_drugiej(wfirma):
    generate_and_send_invoice(ORDER_ID)
    wfirma.fail_add = "timeout"
    assert generate_correction_invoice(ORDER_ID, reason="Zwrot")["success"] is False
    wfirma.fail_add = None
    result = generate_correction_invoice(ORDER_ID, reason="Zwrot")
    assert result["success"] is True
    assert result["invoice_number"] == "R 2/2027"
    assert wfirma.add_calls == 2


def test_odczyt_jest_ponawiany_a_brak_polaczenia_przy_add_tez(monkeypatch):
    monkeypatch.setattr("magazyn.wfirma_api.client.time.sleep", lambda _s: None)
    client = WFirmaClient("a", "b")
    post = MagicMock(side_effect=requests.ReadTimeout("x"))
    monkeypatch.setattr("magazyn.wfirma_api.client.requests.post", post)
    with pytest.raises(WFirmaError):
        client.request("invoices/find", data={})
    assert post.call_count == 3

    post = MagicMock(side_effect=requests.ConnectTimeout("x"))
    monkeypatch.setattr("magazyn.wfirma_api.client.requests.post", post)
    with pytest.raises(WFirmaError) as error:
        client.request("invoices/add", data={})
    assert post.call_count == 3
    assert not isinstance(error.value, WFirmaUncertainError)


def test_automat_nie_fakturuje_anulowanych(wfirma):
    from magazyn.order_sync_scheduler import _process_pending_invoices
    from magazyn.services.notification_retry import retry_pending_allegro_notifications

    with get_session() as db:
        db.add(OrderStatusLog(order_id=ORDER_ID, status="anulowano"))
    assert _process_pending_invoices()["processed"] == 0
    retry_pending_allegro_notifications()
    assert wfirma.add_calls == 0

    with get_session() as db:
        db.add(OrderStatusLog(order_id=ORDER_ID, status="pobrano"))
    assert _process_pending_invoices()["success"] == 1
