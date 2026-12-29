"""Zwrot czesci zamowienia odejmuje tylko oddana rzecz."""

import json
from datetime import datetime
from decimal import Decimal

import pytest

from magazyn.db import get_session
from magazyn.domain.dashboard import DashboardService, TimeRanges
from magazyn.domain.financial import FinancialCalculator
from magazyn.models.orders import Order, OrderProduct
from magazyn.models.products import Product, ProductSize, Sale
from magazyn.models.returns import Return
from magazyn.settings_store import settings_store

BOUGHT = int(datetime(2026, 11, 16, 12).timestamp())
START = int(datetime(2026, 11, 1).timestamp())
END = int(datetime(2026, 12, 1).timestamp())


def _seed(items, *, with_sales=True):
    with get_session() as db:
        order = Order(
            order_id="ord_part", platform="allegro", date_add=BOUGHT,
            payment_done=300, payment_method_cod=False,
            real_profit_sale_price=300, real_profit_purchase_cost=170,
            real_profit_packaging_cost=Decimal("0.16"),
            real_profit_allegro_fees=30, real_profit_amount=Decimal("99.84"),
            real_profit_fee_source="api", real_profit_is_final=True,
        )
        db.add(order)
        db.flush()
        for offer, price, cost in (("A", 100, 50), ("B", 200, 120)):
            product = Product(category="Szelki", series=f"Seria {offer}", color="Czarny")
            size = ProductSize(product=product, size="M", quantity=0, barcode=f"code-{offer}")
            db.add_all([product, size])
            db.flush()
            db.add(OrderProduct(
                order_id="ord_part", name=f"Produkt {offer}", quantity=1,
                price_brutto=price, auction_id=offer, product_size_id=size.id,
            ))
            if with_sales:
                db.add(Sale(
                    order_id="ord_part", product_id=product.id, size="M", quantity=1,
                    sale_date="2026-11-17", purchase_cost=cost, sale_price=price,
                ))
        db.add(Return(order_id="ord_part", status="completed", items_json=json.dumps(items)))


def _summary():
    with get_session() as db:
        return FinancialCalculator(db, settings_store).get_period_summary(
            START, END, include_fixed_costs=False
        )


def test_kept_item_stays_in_profit(app):
    with app.app_context():
        _seed([{"name": "Produkt A", "offerId": "A", "quantity": 1}])
        summary = _summary()
        with get_session() as db:
            service = DashboardService(db, settings_store)
            service.time_ranges = TimeRanges(
                now=datetime(2026, 11, 30, 12), today_start=int(datetime(2026, 11, 30).timestamp()),
                week_start_ts=int(datetime(2026, 11, 30).timestamp()), month_start_ts=START,
                prev_week_start_ts=int(datetime(2026, 11, 23).timestamp()),
                current_month_name="Listopad",
            )
            revenue = service.get_revenue_stats()
            records = service.get_sales_records()

    assert (summary.products_sold, summary.returned_qty) == (1, 1)
    assert summary.total_revenue == 200
    assert summary.total_purchase_cost == 120
    assert summary.total_allegro_fees == 20
    # 200 - 120 - 20 - 0,16
    assert summary.gross_profit == Decimal("59.84")
    assert (revenue.today, revenue.month) == (0.0, 200.0)
    assert records.max_profit_amount == pytest.approx(59.84)


def test_cost_without_sale_is_split_by_value(app):
    with app.app_context():
        _seed([{"name": "Produkt A", "quantity": 1}], with_sales=False)
        summary = _summary()
    # Oddano 1/3 wartosci, wiec zostaje 2/3 z kosztu 170
    assert summary.total_purchase_cost == Decimal("113.33")


@pytest.mark.parametrize("items", [
    [{"offerId": "A", "quantity": 1}, {"offerId": "B", "quantity": 1}],
    [{"name": "Nieznany", "quantity": 1}],
    [],
])
def test_full_or_unclear_return_drops_whole_order(app, items):
    with app.app_context():
        _seed(items)
        summary = _summary()
    assert (summary.products_sold, summary.total_revenue) == (0, 0)
