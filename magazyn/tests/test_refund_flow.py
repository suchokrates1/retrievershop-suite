"""Zwroty pieniedzy: raz, we wlasciwej kwocie i kazdy z wlasna korekta."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from magazyn.allegro_api.refunds import build_partial_refund_details
from magazyn.db import get_session
from magazyn.domain.financial import FinancialCalculator
from magazyn.models.invoices import InvoiceCorrection
from magazyn.models.orders import Order, OrderProduct, OrderStatusLog
from magazyn.models.returns import Return
from magazyn.services import return_refunds, return_woo
from magazyn.services.agent_state import read_state
from magazyn.services.invoice_corrections import (
    MAX_ATTEMPTS,
    match_return_to_lines,
    retry_corrections,
)
from magazyn.services.invoice_service import (
    generate_and_send_invoice,
    generate_correction_invoice,
    generate_variant_correction_invoice,
    retry_invoice_emails,
)
from magazyn.services.return_core import create_return_from_order, expire_stale_returns
from magazyn.services.return_corrections import process_not_collected_corrections
from magazyn.services.return_refunds import (
    check_refund_eligibility,
    process_bank_transfer_refund,
    process_refund,
)
from magazyn.tests.test_wfirma_once import ORDER_ID, wfirma  # noqa: F401

WOO = "woo_500"
IBAN = "PL" + "1" * 26


class FakeShop:
    """Zwroty w sklepie; ``lose_answer``: sklep oddal pieniadze, odpowiedz zginela."""

    def __init__(self, monkeypatch):
        self.refunds = []
        self.lose_answer = False
        monkeypatch.setattr(
            "magazyn.woocommerce_api.refunds.list_order_refunds", lambda _id: list(self.refunds)
        )
        monkeypatch.setattr("magazyn.woocommerce_api.refunds.create_order_refund", self.create)

    def create(self, _id, *, amount, reason, api_refund=True):
        time.sleep(0.2)
        self.refunds.append(
            {"id": len(self.refunds) + 1, "amount": str(amount), "reason": reason}
        )
        if self.lose_answer:
            return {"success": False, "error": "timeout"}
        return {"success": True, "refund_id": len(self.refunds), "error": None}


@pytest.fixture
def shop(monkeypatch):
    return FakeShop(monkeypatch)


def _order(order_id=WOO, products=(("Obroza", 2, 50), ("Smycz", 1, 30)), delivery=15, **fields):
    total = sum(quantity * price for _n, quantity, price in products) + delivery
    with get_session() as db:
        db.add(Order(
            order_id=order_id, external_order_id=order_id.split("_")[1],
            platform="woocommerce" if order_id.startswith("woo") else "allegro",
            customer_name="Anna Testowa", payment_done=Decimal(total),
            delivery_price=Decimal(delivery), payment_method="BLIK (PayU)", **fields,
        ))
        db.flush()
        for name, quantity, price in products:
            db.add(OrderProduct(
                order_id=order_id, name=name, quantity=quantity, price_brutto=Decimal(price)
            ))


def _return(order_id=WOO, items=(("Obroza", 1),), status="delivered", **fields):
    with get_session() as db:
        row = Return(
            order_id=order_id, status=status,
            items_json=json.dumps([{"name": n, "quantity": q} for n, q in items]), **fields,
        )
        db.add(row)
        db.flush()
        return row.id


def _get(model, row_id):
    with get_session() as db:
        return db.get(model, row_id)


def _corrections(order_id):
    with get_session() as db:
        return (
            db.query(InvoiceCorrection).filter_by(order_id=order_id)
            .order_by(InvoiceCorrection.id).all()
        )


# --- jeden zwrot pieniedzy ---------------------------------------------------


def test_powtorka_po_zgubionej_odpowiedzi_nie_oddaje_drugi_raz(app, shop):
    _order()
    return_id = _return()
    shop.lose_answer = True
    assert process_refund(WOO, delivery_cost_covered=True)[0] is False

    shop.lose_answer = False
    ok, message = process_refund(WOO, delivery_cost_covered=False)
    assert ok and "65.00" in message
    assert len(shop.refunds) == 1
    row = _get(Return, return_id)
    assert (row.refunded_amount, row.refunded_delivery) == (Decimal("65.00"), True)
    assert process_refund(WOO, return_id=return_id)[0] is False
    assert len(shop.refunds) == 1


def test_bez_sprawdzenia_sklepu_nie_ma_zwrotu(app, shop, monkeypatch):
    _order()
    _return()
    monkeypatch.setattr(
        "magazyn.woocommerce_api.refunds.list_order_refunds",
        MagicMock(side_effect=RuntimeError("sklep nie odpowiada")),
    )
    ok, message = process_refund(WOO)
    assert not ok and "sklep nie odpowiada" in message
    assert shop.refunds == []


def test_postgres_dwa_klikniecia_to_jeden_zwrot(postgres, shop):
    _order()
    _return()
    with ThreadPoolExecutor(2) as pool:
        results = [
            future.result()[0]
            for future in [pool.submit(process_refund, WOO) for _ in range(2)]
        ]
    assert sorted(results) == [False, True]
    assert len(shop.refunds) == 1


def _allegro(monkeypatch, *, lines, delivery="12.00", answers=()):
    """Podstaw Allegro; zwraca liste wyslanych polecen zwrotu."""
    sent, answers = [], list(answers)
    monkeypatch.setattr(return_refunds.settings_store.settings, "ALLEGRO_ACCESS_TOKEN", "t")
    checkout = {
        "payment": {"id": "p"},
        "delivery": {"cost": {"amount": delivery, "currency": "PLN"}},
        "lineItems": [
            {"id": line_id, "quantity": quantity, "offer": {"id": offer, "name": name},
             "price": {"amount": price, "currency": "PLN"}}
            for line_id, offer, name, quantity, price in lines
        ],
    }
    monkeypatch.setattr(return_refunds.allegro_api, "get_checkout_form", lambda *_a: (checkout, None))

    def initiate(**kwargs):
        sent.append(kwargs)
        return answers.pop(0) if answers else (True, "ok", {})

    monkeypatch.setattr(return_refunds.allegro_api, "initiate_refund", initiate)
    return sent


def test_allegro_dostaje_to_samo_polecenie_przy_powtorce(app, monkeypatch):
    _order("allegro_7", products=(("Obroza", 1, 50),), delivery=12)
    _return("allegro_7")
    sent = _allegro(
        monkeypatch, lines=[("l1", "o1", "Obroza", 1, "50.00")],
        answers=[(False, "timeout", None)],
    )
    assert process_refund("allegro_7")[0] is False
    assert process_refund("allegro_7")[0] is True
    assert sent[0]["command_id"] == sent[1]["command_id"]


# --- kwota --------------------------------------------------------------------


@pytest.mark.parametrize("with_delivery", [True, False])
def test_kwota_z_okna_jest_kwota_wyslana(app, shop, with_delivery):
    _order()
    _return()
    _ok, _message, details = check_refund_eligibility(WOO)
    shown = details["items_amount"] + (details["delivery_amount"] if with_delivery else 0)
    ok, _message = process_refund(WOO, with_delivery, shown_amount=f"{shown:.2f}")
    assert ok
    assert Decimal(shop.refunds[0]["amount"]) == Decimal(str(shown))


def test_inna_kwota_niz_w_oknie_zatrzymuje_zwrot(app, shop):
    _order()
    _return()
    ok, message = process_refund(WOO, True, shown_amount="999.00")
    assert not ok and "999.00" in message
    assert shop.refunds == []


def test_zwrot_bez_listy_pozycji_bez_dostawy(app, shop):
    _order()
    _return(items=())
    assert process_refund(WOO, False)[0]
    assert Decimal(shop.refunds[0]["amount"]) == 130


@pytest.mark.parametrize("with_delivery, amount", [(True, "62.00"), (False, "50.00")])
def test_allegro_kwota_i_dostawa(app, monkeypatch, with_delivery, amount):
    _order("allegro_8", products=(("Obroza", 2, 50),), delivery=12)
    return_id = _return("allegro_8")
    sent = _allegro(monkeypatch, lines=[("l1", "o1", "Obroza", 2, "50.00")])
    details = check_refund_eligibility("allegro_8")[2]
    assert details["is_partial"] is True
    assert (details["items_amount"], details["delivery_amount"]) == (50.0, 12.0)
    assert details["amount"] == details["total_amount"] == 62.0
    assert process_refund("allegro_8", with_delivery, shown_amount=amount)[0]
    assert sent[0]["delivery_cost_covered"] is with_delivery
    assert _get(Return, return_id).refunded_amount == Decimal(amount)


def test_ta_sama_oferta_w_dwoch_liniach():
    checkout = {"lineItems": [
        {"id": "a", "quantity": 1, "offer": {"id": "1", "name": "X"}, "price": {"amount": "10"}},
        {"id": "b", "quantity": 2, "offer": {"id": "1", "name": "X"}, "price": {"amount": "8"}},
    ]}
    details, error = build_partial_refund_details([{"offerId": "1", "quantity": 2}], checkout)
    assert error is None
    assert [(line["id"], line["quantity"]) for line in details["line_items"]] == [("a", 1), ("b", 1)]
    assert details["items_amount"] == 18.0
    assert details["is_partial"] is True


# --- kilka zwrotow ------------------------------------------------------------


def test_kazdy_zwrot_rozliczany_osobno_a_dostawa_raz(app, shop):
    _order()
    first, second = _return(), _return(items=(("Smycz", 1),))
    assert process_refund(WOO, return_id=second)[0]
    assert _get(Return, first).refund_processed is False
    details = check_refund_eligibility(WOO, first)[2]
    assert details["delivery_amount"] == 0
    assert process_refund(WOO)[0]
    assert [Decimal(row["amount"]) for row in shop.refunds] == [45, 50]


def test_nowy_wniosek_to_nowy_zwrot_a_stary_zostaje(app):
    _order()
    settled = _return(status="completed", refund_processed=True, woo_withdrawal_id="1")
    order = _get(Order, WOO)
    new = create_return_from_order(order, woo_withdrawal_id="2", items=[{"name": "Smycz"}])
    assert new.id != settled
    again = create_return_from_order(order, woo_withdrawal_id="1", status="pending")
    assert (again.id, again.status) == (settled, "completed")


def test_wniosek_dolacza_do_otwartego_zwrotu_bez_cofania_statusu(app):
    _order()
    manual = _return(status="in_transit")
    row = create_return_from_order(_get(Order, WOO), woo_withdrawal_id="3")
    assert (row.id, row.status, row.woo_withdrawal_id) == (manual, "in_transit", "3")


def test_karta_zamowienia_pozwala_wybrac_zwrot(app, client, login):
    _order()
    first, second = _return(), _return(items=(("Smycz", 1),), status="in_transit")
    page = client.get(f"/order/{WOO}?return_id={second}").get_data(as_text=True)
    assert f'name="return_id" value="{second}"' in page
    assert f"return_id={first}" in page
    assert f'name="return_id" value="{first}"' in client.get(f"/order/{WOO}").get_data(as_text=True)


@pytest.mark.parametrize(
    "refunds, whole, settled",
    [(["-50.00"], False, [True, False]), (["-20.00"], False, [False, False]),
     (["-145.00"], False, [True, True]), ([], True, [True, True])],
)
def test_czesciowy_zwrot_w_sklepie_nie_zamyka_wiekszego(app, refunds, whole, settled):
    _order()
    ids = [_return(), _return(items=(("Obroza", 1), ("Smycz", 1)))]
    return_woo.mark_woo_return_refunded_from_order(
        WOO, [{"total": total} for total in refunds], whole_order=whole
    )
    assert [_get(Return, row_id).refund_processed for row_id in ids] == settled


def test_nasz_zwrot_wykryty_w_sklepie_dostaje_korekte(app):
    _order(wfirma_invoice_id=5)
    return_id = _return()
    reason = f"Zwrot {return_refunds.refund_marker(return_id)}"
    return_woo.mark_woo_return_refunded_from_order(WOO, [{"total": "-50", "reason": reason}])
    assert [row.return_id for row in _corrections(WOO)] == [return_id]


@pytest.mark.parametrize("refunded, delivery", [("-50.00", [False]), ("-65.00", [True])])
def test_reczny_zwrot_w_sklepie_sam_wystawia_korekte(app, refunded, delivery):
    _order(wfirma_invoice_id=5)
    return_id = _return()
    return_woo.mark_woo_return_refunded_from_order(WOO, [{"total": refunded}])
    return_woo.mark_woo_return_refunded_from_order(WOO, [{"total": refunded}])
    rows = _corrections(WOO)
    assert [row.return_id for row in rows] == [return_id]
    assert [json.loads(row.options_json)["include_delivery"] for row in rows] == delivery
    assert _get(Return, return_id).refunded_delivery is delivery[0]


def test_reczny_zwrot_calego_zamowienia_koryguje_dostawe_raz(app):
    _order(wfirma_invoice_id=5)
    _return(items=(("Obroza", 2),))
    _return(items=(("Smycz", 1),))
    return_woo.mark_woo_return_refunded_from_order(WOO, [], whole_order=True)
    options = [json.loads(row.options_json)["include_delivery"] for row in _corrections(WOO)]
    assert options == [False, True]


def test_reczny_zwrot_innej_kwoty_zostawia_korekte_czlowiekowi(app, monkeypatch):
    alerts = []
    monkeypatch.setattr(return_woo, "send_critical_alert", lambda *args: alerts.append(args))
    _order(wfirma_invoice_id=5)
    return_id = _return()
    return_woo.mark_woo_return_refunded_from_order(WOO, [{"total": "-58"}])
    assert _get(Return, return_id).refund_processed
    assert _corrections(WOO) == [] and len(alerts) == 1


# --- korekty --------------------------------------------------------------------


def _contents(document):
    return [
        ((row["invoicecontent"].get("parent") or {}).get("id"),
         row["invoicecontent"]["name"], row["invoicecontent"]["count"])
        for row in document["invoicecontents"]
    ]


def _allegro_return(items, **fields):
    return _return(ORDER_ID, items=items, **fields)


def test_zwrot_po_zamianie_wariantu_ma_wlasna_korekte(wfirma):  # noqa: F811
    generate_and_send_invoice(ORDER_ID)
    assert generate_variant_correction_invoice(ORDER_ID, "Szelki", "Szelki XL")["success"]
    return_id = _allegro_return([("Szelki", 1)])  # Allegro zna tylko nazwe z oferty
    result = generate_correction_invoice(ORDER_ID, reason="Zwrot", return_id=return_id)
    assert result["success"] and not result["errors"]
    assert _contents(wfirma.documents[1]) == [(90000, "Szelki", 0), (None, "Szelki XL", 1)]
    # Druga korekta wskazuje pozycje z pierwszej korekty, a dokument zrodlowy to faktura.
    assert _contents(wfirma.documents[2]) == [(90101, "Szelki XL", 0)]
    assert wfirma.documents[2]["parent"] == {"id": 900}

    again = generate_correction_invoice(ORDER_ID, reason="Zwrot", return_id=return_id)
    assert again["already_exists"] and wfirma.add_calls == 3


def test_dwa_zwroty_dwie_korekty(wfirma):  # noqa: F811
    with get_session() as db:
        db.query(OrderProduct).filter_by(order_id=ORDER_ID).update({"quantity": 3})
    generate_and_send_invoice(ORDER_ID)
    for taken, left in ((1, 2), (2, 0)):
        return_id = _allegro_return([("Szelki", taken)])
        assert generate_correction_invoice(ORDER_ID, reason="Zwrot", return_id=return_id)["success"]
        assert _contents(wfirma.documents[-1])[0][2] == left
    assert wfirma.add_calls == 3


def test_nieodebrana_po_zamianie_wariantu_dostaje_korekte(wfirma):  # noqa: F811
    generate_and_send_invoice(ORDER_ID)
    generate_variant_correction_invoice(ORDER_ID, "Szelki", "Szelki XL")
    _return(ORDER_ID, status="not_collected")
    assert process_not_collected_corrections()["success"] == 1
    assert process_not_collected_corrections()["processed"] == 0
    assert _contents(wfirma.documents[-1]) == [(90101, "Szelki XL", 0)]


def test_nieudana_korekta_jest_w_komunikacie_i_wraca(wfirma, monkeypatch):  # noqa: F811
    generate_and_send_invoice(ORDER_ID)
    return_id = _allegro_return([("Szelki", 1)])
    wfirma.fail_add = "timeout"
    ok, message, _payload = process_bank_transfer_refund(
        ORDER_ID, iban=IBAN, recipient="Jan Testowy", amount="199"
    )
    assert ok and "korekta nie zostala wystawiona" in message and "ponowi" in message
    wfirma.fail_add = None
    assert retry_corrections() == {"processed": 1, "success": 1, "errors": 0}
    assert retry_corrections()["processed"] == 0
    (row,) = _corrections(ORDER_ID)
    assert (row.return_id, row.wfirma_number) == (return_id, "R 2/2027")
    assert wfirma.add_calls == 2


def test_po_wyczerpaniu_prob_jest_alert(wfirma, monkeypatch):  # noqa: F811
    alert = MagicMock()
    monkeypatch.setattr("magazyn.services.invoice_corrections.send_critical_alert", alert)
    generate_and_send_invoice(ORDER_ID)
    generate_correction_invoice(ORDER_ID, return_id=_allegro_return([("Inny produkt", 1)]))
    for _ in range(MAX_ATTEMPTS + 2):
        retry_corrections()
    alert.assert_called_once()
    assert ORDER_ID in alert.call_args.args[1]


def test_dwie_pozycje_o_tej_samej_nazwie():
    lines = [
        {"id": 1, "name": "Szelki", "count": "1.0000"},
        {"id": 2, "name": "Szelki", "count": "1.0000"},
        {"id": 3, "name": "Dostawa: InPost", "count": "1.0000"},
    ]
    item = {"name": "Szelki", "quantity": 1}
    assert match_return_to_lines([item, item], lines) == ({1: 0, 2: 0}, [])
    both = match_return_to_lines([{"name": "Szelki", "quantity": 2}], lines, include_delivery=True)
    assert both == ({1: 0, 2: 0, 3: 0}, [])


def test_nadmiar_nie_schodzi_z_podobnego_produktu():
    lines = [{"id": 1, "name": "Obroza", "count": 1}, {"id": 2, "name": "Obroza skorzana", "count": 1}]
    changed, warnings = match_return_to_lines([{"name": "Obroza", "quantity": 2}], lines)
    assert changed == {1: 0}
    assert len(warnings) == 1


# --- mail z faktura -----------------------------------------------------------------


def test_bez_pdf_nie_ma_maila_a_potem_jest_jeden(wfirma, monkeypatch):  # noqa: F811
    from magazyn.wfirma_api.client import WFirmaClient

    with monkeypatch.context() as patch:
        patch.setattr(WFirmaClient, "download", MagicMock(side_effect=RuntimeError("brak PDF")))
        result = generate_and_send_invoice(ORDER_ID)
    assert result["success"] and "brak PDF" in result["errors"][0]
    wfirma.sent.assert_not_called()
    assert retry_invoice_emails()["success"] == 1
    assert retry_invoice_emails()["processed"] == 0
    wfirma.sent.assert_called_once()
    assert wfirma.sent.call_args.kwargs["pdf_data"].startswith(b"%PDF")


def test_nieudany_mail_z_korekta_wraca(wfirma):  # noqa: F811
    generate_and_send_invoice(ORDER_ID)
    wfirma.sent.reset_mock(side_effect=True)
    wfirma.sent.side_effect = RuntimeError("SMTP")
    result = generate_correction_invoice(ORDER_ID, return_id=_allegro_return([("Szelki", 1)]))
    assert result["success"] and "SMTP" in result["errors"][0]
    wfirma.sent.side_effect = None
    assert retry_corrections()["success"] == 1
    assert retry_corrections()["processed"] == 0
    assert wfirma.add_calls == 2


# --- wygasanie i wnioski ze sklepu ---------------------------------------------------


@pytest.mark.parametrize(
    "method, age, status",
    [(None, 17, "cancelled"), ("self", 17, "pending"), ("self", 46, "cancelled")],
)
def test_paczka_wyslana_przez_klienta_nie_wygasa_w_drodze(app, method, age, status):
    _order()
    return_id = _return(
        status="pending", return_ship_method=method,
        created_at=datetime.utcnow() - timedelta(days=age),
    )
    expire_stale_returns()
    assert _get(Return, return_id).status == status


def test_pominiety_wniosek_jest_pobierany_ponownie(app, monkeypatch):
    rows = [
        {"withdrawal_id": 11, "order_id": 500, "items": [{"name": "Obroza", "qty": 1}]},
        {"withdrawal_id": 12, "order_id": 501, "items": [{"name": "Smycz", "qty": 1}]},
    ]
    monkeypatch.setattr(
        return_woo, "_poll_withdrawals_from_wp",
        lambda *, after_id=0, limit=50: [r for r in rows if r["withdrawal_id"] > after_id][:limit],
    )
    _order("woo_501")
    first = return_woo.check_woo_customer_returns()
    assert (first["created"], first["errors"]) == (1, 1)
    _order("woo_500")
    second = return_woo.check_woo_customer_returns()
    assert (second["created"], second["errors"]) == (1, 0)
    assert return_woo.check_woo_customer_returns()["fetched"] == 0
    with get_session() as db:
        assert json.loads(read_state(db, "woo_withdrawals")) == {"cursor": 12, "failed": {}}
        assert db.query(OrderStatusLog).filter_by(order_id="woo_500", status="zwrot").count() == 1


# --- zysk Allegro -------------------------------------------------------------------


def _snapshot(billing, *, age_days, **order):
    order = SimpleNamespace(**{
        "date_add": int(time.time()) - age_days * 86400,
        "real_profit_allegro_fees": None, "real_profit_fee_source": None, **order,
    })
    return FinancialCalculator(None, None)._snapshot_from_billing(billing, order)


def test_zysk_nie_jest_ostateczny_przed_oplata_za_wysylke():
    billing = {
        "total_fees": Decimal("20"), "shipping_fee": Decimal("0"), "entries": [{}],
        "estimated_shipping": {"x": 1}, "total_fees_with_estimate": Decimal("29"),
    }
    young = _snapshot(billing, age_days=3)
    assert (young["fees"], young["billing_complete"]) == (29, False)
    old = _snapshot(billing, age_days=60)
    assert (old["fees"], old["billing_complete"], old["shipping_estimated"]) == (20, True, False)
    billing |= {"shipping_fee": Decimal("9"), "estimated_shipping": None}
    assert _snapshot(billing, age_days=3)["billing_complete"] is True


def test_puste_rozliczenie_nie_zeruje_znanych_oplat():
    billing = {"total_fees": Decimal("0"), "shipping_fee": Decimal("0"), "entries": []}
    snapshot = _snapshot(
        billing, age_days=400, real_profit_allegro_fees=Decimal("31"), real_profit_fee_source="api"
    )
    assert (snapshot["fees"], snapshot["billing_complete"]) == (31, True)
