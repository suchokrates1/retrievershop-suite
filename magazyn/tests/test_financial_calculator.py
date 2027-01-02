"""Testy jednostkowe dla domain/financial.py - FinancialCalculator.

Pokrywaja:
- get_packaging_cost() - pobieranie kosztu pakowania
- get_purchase_cost_for_product() - koszt zakupu produktu
- get_purchase_cost_for_order() - koszt zakupu zamowienia
- calculate_order_profit() - pelen rozklad zysku
"""
import time
from decimal import Decimal
from unittest.mock import MagicMock, patch

from magazyn.domain.financial import FinancialCalculator, ProfitBreakdown


class TestPackagingCost:
    """Testy pobierania kosztu pakowania."""

    def test_default_packaging_cost(self):
        """Domyslny koszt pakowania to 0.16 PLN."""
        calc = FinancialCalculator(MagicMock(), settings_store=None)
        assert calc.get_packaging_cost() == Decimal("0.16")

    def test_custom_packaging_cost(self):
        """Koszt z ustawien powinien nadpisac domyslny."""
        settings = MagicMock()
        settings.get.return_value = "0.50"
        calc = FinancialCalculator(MagicMock(), settings_store=settings)
        assert calc.get_packaging_cost() == Decimal("0.50")

    def test_empty_setting_uses_default(self):
        """Puste ustawienie wraca do domyslnego."""
        settings = MagicMock()
        settings.get.return_value = None
        calc = FinancialCalculator(MagicMock(), settings_store=settings)
        assert calc.get_packaging_cost() == Decimal("0.16")


class TestPurchaseCostForProduct:
    """Testy kosztu zakupu produktu."""

    def test_returns_weighted_average_from_stock(self):
        """Preferuje biezaca srednia wazona (stock_value / quantity)."""
        product_size = MagicMock()
        product_size.quantity = 2
        product_size.stock_value = Decimal("50.00")  # srednia 25

        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = product_size

        calc = FinancialCalculator(db, settings_store=None)
        cost = calc.get_purchase_cost_for_product(product_id=1, size="M", quantity=2)
        assert cost == Decimal("50.00")

    def test_falls_back_to_latest_batch_when_no_stock(self):
        """Brak stanu/wartosci -> ostatnia znana cena dostawy."""
        batch = MagicMock()
        batch.price = Decimal("25.00")

        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        db.query.return_value.filter.return_value.order_by.return_value.first.return_value = batch

        calc = FinancialCalculator(db, settings_store=None)
        cost = calc.get_purchase_cost_for_product(product_id=1, size="M", quantity=2)
        assert cost == Decimal("50.00")

    def test_no_data_returns_zero(self):
        """Brak stanu i brak partii zwraca 0."""
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        db.query.return_value.filter.return_value.order_by.return_value.first.return_value = None

        calc = FinancialCalculator(db, settings_store=None)
        cost = calc.get_purchase_cost_for_product(product_id=99, size="XL")
        assert cost == Decimal("0")


class TestPurchaseCostForOrder:
    """Testy kosztu zakupu dla zamowienia."""

    def test_sums_costs_for_all_products(self):
        """Sumuje koszty zakupu dla wszystkich produktow w zamowieniu."""
        # Mock order products
        op1 = MagicMock()
        op1.product_size = MagicMock()
        op1.product_size.product = MagicMock()
        op1.product_size.product_id = 1
        op1.product_size.size = "M"
        op1.quantity = 1
        op1.auction_id = None

        op2 = MagicMock()
        op2.product_size = MagicMock()
        op2.product_size.product = MagicMock()
        op2.product_size.product_id = 2
        op2.product_size.size = "L"
        op2.quantity = 2
        op2.auction_id = None

        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [op1, op2]
        # Brak realnych Sale.purchase_cost dla tego zamowienia (jeszcze niewyslane)
        # -> get_purchase_cost_for_order spada do szacunku per-produkt.
        db.query.return_value.filter.return_value.group_by.return_value.all.return_value = []

        calc = FinancialCalculator(db, settings_store=None)

        # Mock get_purchase_cost_for_product
        with patch.object(calc, 'get_purchase_cost_for_product') as mock_cost:
            mock_cost.side_effect = [Decimal("20.00"), Decimal("50.00")]
            total, is_actual = calc.get_purchase_cost_for_order("order-123", with_source=True)

        assert total == Decimal("70.00")
        assert is_actual is False

    def test_no_products_returns_zero(self):
        """Zamowienie bez produktow zwraca 0."""
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = []
        db.query.return_value.filter.return_value.group_by.return_value.all.return_value = []

        calc = FinancialCalculator(db, settings_store=None)
        total = calc.get_purchase_cost_for_order("order-empty")
        assert total == Decimal("0")

    def test_uses_actual_sale_cost_when_available(self):
        """Gdy istnieje Sale.order_id dla produktu, uzywa realnego kosztu FIFO
        zamiast szacunku z najnowszej dostawy."""
        op1 = MagicMock()
        op1.product_size = MagicMock()
        op1.product_size.product = MagicMock()
        op1.product_size.product_id = 1
        op1.product_size.size = "M"
        op1.quantity = 2
        op1.auction_id = None

        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [op1]
        db.query.return_value.filter.return_value.group_by.return_value.all.return_value = [
            (1, "M", Decimal("18.50")),
        ]

        calc = FinancialCalculator(db, settings_store=None)
        with patch.object(calc, 'get_purchase_cost_for_product') as mock_cost:
            total, is_actual = calc.get_purchase_cost_for_order("order-shipped", with_source=True)

        mock_cost.assert_not_called()
        assert total == Decimal("18.50")
        assert is_actual is True

    def test_zero_actual_sale_cost_falls_back_to_estimate(self):
        """Sale.purchase_cost=0 nie jest traktowane jako rzeczywisty koszt."""
        op1 = MagicMock()
        op1.product_size = MagicMock()
        op1.product_size.product = MagicMock()
        op1.product_size.product_id = 1
        op1.product_size.size = "L"
        op1.quantity = 1
        op1.auction_id = None

        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [op1]
        db.query.return_value.filter.return_value.group_by.return_value.all.return_value = [
            (1, "L", Decimal("0.00")),
        ]

        calc = FinancialCalculator(db, settings_store=None)
        with patch.object(calc, "get_purchase_cost_for_product") as mock_cost:
            mock_cost.return_value = Decimal("134.33")
            total, is_actual = calc.get_purchase_cost_for_order(
                "order-zero-stock", with_source=True
            )

        mock_cost.assert_called_once_with(1, "L", 1)
        assert total == Decimal("134.33")
        assert is_actual is False


class TestCalculateOrderProfit:
    """Testy pelnej kalkulacji zysku."""

    def test_profit_formula(self):
        """Zysk = cena sprzedazy - oplaty allegro - koszt zakupu - koszt pakowania."""
        order = MagicMock()
        order.payment_done = "100.00"
        order.order_id = "allegro_order-1"
        order.delivery_method = None
        order.external_order_id = None
        order.payment_method_cod = False
        order.payment_method = ""
        order.real_profit_allegro_fees = None
        order.real_profit_is_final = False

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(
            calc,
            "_resolve_fee_snapshot",
            return_value={
                "fees": Decimal("12.30"),
                "fee_source": "estimated",
                "shipping_estimated": False,
                "billing_complete": True,
                "error": None,
            },
        ):
            with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("30.00")):
                with patch.object(calc, 'get_packaging_cost', return_value=Decimal("0.16")):
                    result = calc.calculate_order_profit(order)

        assert isinstance(result, ProfitBreakdown)
        assert result.sale_price == Decimal("100.00")
        assert result.allegro_fees == Decimal("12.30")
        assert result.purchase_cost == Decimal("30.00")
        assert result.packaging_cost == Decimal("0.16")
        expected_profit = Decimal("100.00") - Decimal("12.30") - Decimal("30.00") - Decimal("0.16")
        assert result.profit == expected_profit
        assert result.fee_source == 'estimated'

    def test_profit_with_api_fees(self):
        """Zysk z rzeczywistymi oplatami z API."""
        order = MagicMock()
        order.payment_done = "200.00"
        order.order_id = "allegro_order-2"
        order.delivery_method = "InPost"
        order.external_order_id = "ext-uuid-123"
        order.payment_method_cod = False
        order.payment_method = ""
        order.real_profit_allegro_fees = None
        order.real_profit_is_final = False

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(
            calc,
            "_resolve_fee_snapshot",
            return_value={
                "fees": Decimal("25.50"),
                "fee_source": "api",
                "shipping_estimated": False,
                "billing_complete": True,
                "error": None,
            },
        ):
            with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("60.00")):
                with patch.object(calc, 'get_packaging_cost', return_value=Decimal("0.16")):
                    result = calc.calculate_order_profit(order)

        assert result.fee_source == 'api'
        assert result.profit == Decimal("200.00") - Decimal("25.50") - Decimal("60.00") - Decimal("0.16")

    def test_woo_profit_uses_payment_and_shipping_not_allegro(self):
        """Woo: WooPayments + InPost, bez 12.3% Allegro."""
        order = MagicMock()
        order.payment_done = "100.00"
        order.order_id = "woo_42"
        order.external_order_id = "42"
        order.delivery_method = "InPost Paczkomat"
        order.delivery_point_id = "WAW1"
        order.payment_method = "card"
        order.payment_method_cod = False
        order.products_json = None
        order.real_profit_allegro_fees = None
        order.real_profit_is_final = False

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch(
            "magazyn.woocommerce_api.payments.get_order_payment_fees",
            return_value={
                "success": True,
                "fees": Decimal("2.50"),
                "fee_source": "api",
                "error": None,
            },
        ):
            with patch(
                "magazyn.domain.shop_shipping.resolve_seller_shipping_cost",
                return_value={
                    "cost": Decimal("16.49"),
                    "source": "estimated",
                    "is_estimated": True,
                },
            ):
                with patch.object(
                    calc, "get_purchase_cost_for_order", return_value=Decimal("40.00")
                ):
                    with patch.object(
                        calc, "get_packaging_cost", return_value=Decimal("0.16")
                    ):
                        result = calc.calculate_order_profit(order)

        # 2.50 payment + 16.49 shipping
        assert result.allegro_fees == Decimal("18.99")
        assert result.shipping_estimated is True
        assert result.billing_complete is False
        assert result.profit == (
            Decimal("100.00") - Decimal("18.99") - Decimal("40.00") - Decimal("0.16")
        )

    def test_profit_uses_prefetched_billing(self):
        """Jesli billing zostal pobrany wczesniej, kalkulacja nie powinna czekac na API."""
        order = MagicMock()
        order.payment_done = "200.00"
        order.order_id = "order-prefetched"
        order.delivery_method = "InPost"
        order.external_order_id = "ext-prefetched-123"

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("60.00")):
            with patch.object(calc, 'get_packaging_cost', return_value=Decimal("0.16")):
                result = calc.calculate_order_profit(
                    order,
                    access_token="token",
                    prefetched_billing={
                        "success": True,
                        "total_fees": Decimal("25.50"),
                        "entries": [{"id": "entry-1"}],
                    },
                )

        assert result.fee_source == 'api'
        assert result.allegro_fees == Decimal("25.50")
        assert result.profit == Decimal("200.00") - Decimal("25.50") - Decimal("60.00") - Decimal("0.16")

    def test_profit_uses_estimated_shipping_until_billing_is_complete(self):
        """Jesli shipping jest tylko estymowany, zapisujemy wartosc tymczasowa i nie oznaczamy jako finalna."""
        order = MagicMock()
        order.payment_done = "200.00"
        order.order_id = "order-estimated-shipping"
        order.date_add = int(time.time())
        order.delivery_method = "InPost"
        order.external_order_id = "ext-estimated-shipping"
        order.real_profit_allegro_fees = None
        order.real_profit_is_final = False

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("60.00")):
            with patch.object(calc, 'get_packaging_cost', return_value=Decimal("0.16")):
                result = calc.calculate_order_profit(
                    order,
                    access_token="token",
                    prefetched_billing={
                        "success": True,
                        "total_fees": Decimal("20.00"),
                        "total_fees_with_estimate": Decimal("28.99"),
                        "entries": [{"id": "entry-1"}],
                        "estimated_shipping": {"estimated_cost": Decimal("8.99")},
                    },
                )

        assert result.fee_source == 'api'
        assert result.allegro_fees == Decimal("28.99")
        assert result.billing_complete is False
        assert result.shipping_estimated is True

    def test_refresh_order_profit_cache_reuses_final_cached_fees_without_token(self):
        """Synchronizacja zamowienia nie moze degradowac finalnie policzonych oplat Allegro."""
        order = MagicMock()
        order.payment_done = "150.00"
        order.order_id = "order-final-cache"
        order.delivery_method = "InPost"
        order.external_order_id = "ext-final-cache"
        order.real_profit_allegro_fees = Decimal("17.50")
        order.real_profit_is_final = True
        order.real_profit_fee_source = "api"
        order.real_profit_shipping_estimated = False
        order.real_profit_error = None

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("40.00")):
            with patch.object(calc, 'get_packaging_cost', return_value=Decimal("0.16")):
                result = calc.refresh_order_profit_cache(order)

        assert result.allegro_fees == Decimal("17.50")
        assert result.billing_complete is True
        assert order.real_profit_is_final is True
        assert order.real_profit_allegro_fees == Decimal("17.50")

    def test_zero_payment_profit(self):
        """Zamowienie z zerowa platnoscia."""
        order = MagicMock()
        order.payment_done = 0
        order.order_id = "order-zero"
        order.delivery_method = None
        order.external_order_id = None

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(calc, 'get_allegro_fees', return_value=(Decimal("0"), 'estimated')):
            with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("0")):
                result = calc.calculate_order_profit(order)

        assert result.profit == Decimal("0") - Decimal("0.16")

    def test_manual_order_uses_products_json_commission(self):
        order = MagicMock()
        order.payment_done = "200.00"
        order.order_id = "manual_123_abc"
        order.delivery_method = "Kurier InPost"
        order.external_order_id = None
        order.products_json = (
            '[{"name": "Produkt", "price_brutto": 200.0, "quantity": 1, "commission_fee": 15.0}]'
        )
        order.real_profit_allegro_fees = None
        order.real_profit_is_final = False

        calc = FinancialCalculator(MagicMock(), settings_store=None)

        with patch.object(calc, 'get_purchase_cost_for_order', return_value=Decimal("100.00")):
            with patch.object(calc, 'get_packaging_cost', return_value=Decimal("0.16")):
                result = calc.refresh_order_profit_cache(order)

        assert result.allegro_fees == Decimal("15.00")
        assert result.fee_source == "manual"
        assert result.billing_complete is True
        assert result.shipping_estimated is False
