"""E2E: okno zwrotu pieniedzy pokazuje te kwote, ktora zostanie wyslana."""

import json
from decimal import Decimal

import pytest
from playwright.sync_api import Page, expect

ORDER_ID = "woo_7700"


@pytest.fixture
def shop_order(live_url):
    from magazyn.db import get_session
    from magazyn.models.orders import Order, OrderProduct
    from magazyn.models.returns import Return

    with get_session() as db:
        db.add(Order(
            order_id=ORDER_ID, external_order_id="7700", platform="woocommerce",
            customer_name="Anna Testowa", payment_done=Decimal("115"),
            delivery_price=Decimal("15"), payment_method="BLIK (PayU)",
        ))
        db.flush()
        db.add(OrderProduct(order_id=ORDER_ID, name="Obroza", quantity=2, price_brutto=Decimal("50")))
        row = Return(
            order_id=ORDER_ID, status="delivered",
            items_json=json.dumps([{"name": "Obroza", "quantity": 1}]),
        )
        db.add(row)
        db.flush()
        return_id = row.id
    yield return_id
    with get_session() as db:
        db.query(Return).filter_by(order_id=ORDER_ID).delete()
        db.query(OrderProduct).filter_by(order_id=ORDER_ID).delete()
        db.query(Order).filter_by(order_id=ORDER_ID).delete()


@pytest.mark.e2e
def test_kwota_w_oknie_i_jedno_wyslanie(logged_in_page: Page, live_url: str, shop_order):
    page = logged_in_page
    sent, questions = [], []

    def hold(route):  # bez przejscia na nowa strone widac przycisk po wyslaniu
        sent.append(route.request.post_data_json)
        route.fulfill(status=204)

    page.route("**/process_refund", hold)
    page.on("dialog", lambda dialog: (questions.append(dialog.message), dialog.accept()))
    page.goto(f"{live_url}/order/{ORDER_ID}")
    page.locator("#refundBtn").click()
    dialog = page.locator("#refundModal")
    delivery = dialog.locator("#deliveryCostCovered")
    amount = dialog.get_by_role("row", name="Kwota do zwrotu").locator("td").last

    expect(delivery).not_to_be_checked()  # zwrot czesci zamowienia
    expect(amount).to_have_text("50.00 PLN")
    delivery.check()
    expect(amount).to_have_text("65.00 PLN")

    dialog.locator("#confirmRefund").check()
    submit = dialog.get_by_role("button", name="Zwroc pieniadze")
    submit.click()
    expect(submit).to_be_disabled()
    assert "65.00 PLN" in questions[0]
    assert len(sent) == 1
    assert sent[0]["shown_amount"] == "65.00"
    assert sent[0]["delivery_cost_covered"] == "true"
    assert sent[0]["return_id"] == str(shop_order)


@pytest.mark.e2e
def test_przelew_liczy_dostawe_wedlug_zaznaczenia(logged_in_page: Page, live_url: str, shop_order):
    page = logged_in_page
    page.goto(f"{live_url}/order/{ORDER_ID}")
    page.get_by_role("button", name="Zwrot przelewem").click()
    dialog = page.locator("#bankTransferRefundModal")
    amount = dialog.locator('input[x-model="form.amount"]')
    expect(amount).to_have_value("50.00")
    dialog.get_by_label("Zwroc i skoryguj takze koszt dostawy").check()
    expect(amount).to_have_value("65.00")
    expect(dialog.locator('input[name="amount"]')).to_have_value("65.00")
