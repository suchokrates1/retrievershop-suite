"""
Pakiet blueprintów aplikacji.

Zawiera wyodrebnione blueprinty dla lepszej organizacji kodu.
"""
from .scanning import bp as scanning_bp
from .picking import bp as picking_bp
from .stocktake import bp as stocktake_bp
from .customer_order import bp as customer_order_bp
from .fixed_costs import bp as fixed_costs_bp

__all__ = [
	'scanning_bp',
	'picking_bp',
	'stocktake_bp',
	'customer_order_bp',
	'fixed_costs_bp',
]
