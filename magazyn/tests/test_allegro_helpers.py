"""Testy jednostkowe dla allegro_helpers.py.

Pokrywaja:
- build_inventory_list() - budowanie listy inventory
"""
from unittest.mock import MagicMock

from magazyn.allegro_helpers import build_inventory_list


class TestBuildInventoryList:
    """Testy budowania listy inventory (wylacznie warianty rozmiarowe/SKU)."""

    def test_returns_list(self):
        db = MagicMock()
        db.query.return_value.join.return_value.order_by.return_value.all.return_value = []

        result = build_inventory_list(db)
        assert isinstance(result, list)

    def test_size_entry_has_required_keys(self):
        """Wpisy rozmiarowe musza zawierac wymagane klucze (bez rozroznienia typu -
        dopasowanie jest zawsze na poziomie rozmiaru/SKU)."""
        product = MagicMock()
        product.id = 1
        product.name = "Obroza"
        product.color = "Zielony"

        size = MagicMock()
        size.id = 10
        size.size = "S"
        size.barcode = "5901234567890"
        size.quantity = 5

        db = MagicMock()
        db.query.return_value.join.return_value.order_by.return_value.all.return_value = [(size, product)]

        result = build_inventory_list(db)

        assert len(result) == 1
        entry = result[0]
        assert "id" in entry
        assert "label" in entry
        assert "filter" in entry
        assert "type" not in entry
        assert "5901234567890" in entry["extra"]
        assert "5" in entry["extra"]

    def test_multiple_sizes_all_present(self):
        """Wszystkie warianty rozmiarowe zwrocone przez zapytanie trafiaja na liste."""
        product = MagicMock()
        product.id = 1
        product.name = "Test"
        product.color = None

        size_m = MagicMock()
        size_m.id = 10
        size_m.size = "M"
        size_m.barcode = None
        size_m.quantity = 3

        size_l = MagicMock()
        size_l.id = 11
        size_l.size = "L"
        size_l.barcode = None
        size_l.quantity = 0

        db = MagicMock()
        db.query.return_value.join.return_value.order_by.return_value.all.return_value = [
            (size_m, product),
            (size_l, product),
        ]

        result = build_inventory_list(db)

        assert [entry["id"] for entry in result] == [10, 11]
