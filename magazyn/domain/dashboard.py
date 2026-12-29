"""
Serwis dashboardu - centralizacja logiki pobierania danych dla strony glownej.

Wyodrebniony z app.py dla lepszej organizacji kodu.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import logging
import time
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from ..db import is_postgres
from ..models.allegro import AllegroOffer
from ..models.orders import Order, OrderProduct
from ..models.products import Product, ProductSize, PurchaseBatch
from ..models.returns import Return
from ..status_config import STATS_EXCLUDED_STATUSES
from .financial import FinancialCalculator
from .order_status_query import order_ids_in_status
from .partial_returns import load_partial_returns
from .product_codes import find_size_by_code
from .product_short_names import short_product_name, size_short_name


MONTH_NAMES = [
    'Styczen', 'Luty', 'Marzec', 'Kwiecien', 'Maj', 'Czerwiec',
    'Lipiec', 'Sierpien', 'Wrzesien', 'Pazdziernik', 'Listopad', 'Grudzien'
]


logger = logging.getLogger(__name__)


@dataclass
class TimeRanges:
    """Zakresy czasowe dla dashboardu."""
    now: datetime
    today_start: int
    week_start_ts: int
    month_start_ts: int
    prev_week_start_ts: int
    current_month_name: str
    
    @classmethod
    def create(cls) -> "TimeRanges":
        """Tworzy zakresy czasowe dla biezacego momentu."""
        now = datetime.now()
        today_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        
        week_start = now - timedelta(days=now.weekday())
        week_start_ts = int(week_start.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month_start_ts = int(month_start.timestamp())
        
        prev_week_start_ts = int((week_start - timedelta(days=7)).timestamp())
        
        return cls(
            now=now,
            today_start=today_start,
            week_start_ts=week_start_ts,
            month_start_ts=month_start_ts,
            prev_week_start_ts=prev_week_start_ts,
            current_month_name=MONTH_NAMES[now.month - 1]
        )


@dataclass
class OrderStats:
    """Statystyki zamowien."""
    today: int = 0
    week: int = 0
    month: int = 0
    month_daily_avg: float = 0.0


@dataclass
class RevenueStats:
    """Statystyki przychodow."""
    today: float = 0.0
    week: float = 0.0
    month: float = 0.0


@dataclass
class InventoryStats:
    """Statystyki magazynowe."""
    total_products: int = 0
    total_stock: int = 0
    out_of_stock: int = 0
    low_stock_items: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class AllegroStats:
    """Statystyki ofert Allegro."""
    total_offers: int = 0
    unlinked_offers: int = 0


@dataclass
class PromoStats:
    """Statystyki wyrozien Allegro."""
    active_count: int = 0
    renewing_tomorrow_count: int = 0
    estimated_monthly_cost: float = 0.0
    renewing_tomorrow: List[Dict[str, Any]] = field(default_factory=list)
    active_promotions: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class TrendStats:
    """Statystyki trendow."""
    orders_change: float = 0.0
    revenue_change: float = 0.0
    prev_week_orders: int = 0
    prev_week_revenue: float = 0.0


@dataclass
class SalesRecordsStats:
    """Rekordy sprzedazy i najlepszy miesiac realnego zysku."""
    daily_date: Optional[str] = None
    daily_quantity: int = 0
    monthly_label: Optional[str] = None
    monthly_quantity: int = 0
    max_profit_amount: float = 0.0
    max_profit_month: Optional[str] = None


class DashboardService:
    """
    Serwis do pobierania danych dashboardu.
    
    Uzycie:
        with get_session() as db:
            service = DashboardService(db, settings_store)
            dashboard = service.get_full_dashboard()
    """
    
    def __init__(self, db: Session, settings_store: Any):
        self.db = db
        self.settings = settings_store
        self.time_ranges = TimeRanges.create()
    
    def _countable_order_clause(self):
        """Zlozone zamowienia: wszystkie poza nieoplaconymi."""
        return ~Order.order_id.in_(order_ids_in_status(["nieoplacone"]))

    def _sold_order_clause(self):
        """Sprzedaz: bez nieoplaconych i anulowanych, zwroty nadal sie licza.

        Jedna definicja dla licznika sztuk, rekordow i bestsellerow. Pozniejszy
        zwrot nie zmienia tego, ile sprzedano danego dnia czy miesiaca.
        """
        return ~Order.order_id.in_(
            order_ids_in_status(sorted(STATS_EXCLUDED_STATUSES))
        )

    def get_units_sold(self) -> int:
        """Sztuki sprzedane w biezacym miesiacu (przed odjeciem zwrotow)."""
        tr = self.time_ranges
        return int(
            self.db.query(func.sum(OrderProduct.quantity))
            .join(Order, Order.order_id == OrderProduct.order_id)
            .filter(
                Order.date_add >= tr.month_start_ts,
                Order.date_add <= int(tr.now.timestamp()),
                self._sold_order_clause(),
            )
            .scalar()
            or 0
        )

    @staticmethod
    def _daily_order_average(order_count: int, day_of_month: int) -> float:
        """Srednia zamowien na dzien miesiaca, 1 miejsce po przecinku."""
        if day_of_month <= 0:
            return 0.0
        averaged = (Decimal(order_count) / Decimal(day_of_month)).quantize(
            Decimal("0.1"),
            rounding=ROUND_HALF_UP,
        )
        return float(averaged)

    def get_order_stats(self) -> OrderStats:
        """Pobiera statystyki zamowien.

        Zamowienia w statusie nieoplacone nie wchodza do licznikow.
        """
        tr = self.time_ranges
        now_ts = int(tr.now.timestamp())
        
        orders_today = self.db.query(Order).filter(
            Order.date_add >= tr.today_start,
            Order.date_add <= now_ts,
            self._countable_order_clause(),
        ).count()
        
        orders_week = self.db.query(Order).filter(
            Order.date_add >= tr.week_start_ts,
            Order.date_add <= now_ts,
            self._countable_order_clause(),
        ).count()
        
        orders_month = self.db.query(Order).filter(
            Order.date_add >= tr.month_start_ts,
            Order.date_add <= now_ts,
            self._countable_order_clause(),
        ).count()
        
        return OrderStats(
            today=orders_today,
            week=orders_week,
            month=orders_month,
            month_daily_avg=self._daily_order_average(orders_month, tr.now.day),
        )
    
    def get_revenue_stats(self) -> RevenueStats:
        """Pobiera statystyki przychodow.
        
        Uzywa payment_done (rzeczywiscie zaplacona kwota) zamiast price_brutto,
        aby byc spojny z kalkulacja zysku. Wyklucza zwroty (completed),
        a przy zwrocie czesci zamowienia odejmuje tylko oddane sztuki,
        oraz zamowienia nieoplacone i anulowane.
        """
        from sqlalchemy import select as sa_select
        tr = self.time_ranges
        
        # Wyklucz zamowienia ze zwrotem completed (refundacja zrealizowana)
        return_order_ids = sa_select(Return.order_id).where(
            Return.status == 'completed'
        ).distinct()
        
        partial_returns = load_partial_returns(
            self.db, min(tr.week_start_ts, tr.month_start_ts), int(tr.now.timestamp()) + 1
        ).values()

        def calc_revenue(from_timestamp: int) -> float:
            result = self.db.query(
                func.sum(Order.payment_done)
            ).filter(
                Order.date_add >= from_timestamp,
                Order.date_add <= int(tr.now.timestamp()),
                Order.payment_done > 0,
                ~Order.order_id.in_(return_order_ids),
                self._sold_order_clause(),
            ).scalar()
            kept = sum(
                max(float(p.order.payment_done or 0) - float(p.refunded), 0.0)
                for p in partial_returns
                if p.order.date_add >= from_timestamp
            )
            return float(result or 0) + kept
        
        return RevenueStats(
            today=calc_revenue(tr.today_start),
            week=calc_revenue(tr.week_start_ts),
            month=calc_revenue(tr.month_start_ts)
        )
    
    def get_profit_stats(self, access_token: Optional[str] = None) -> Dict[str, Any]:
        """Pobiera statystyki zysku uzywajac FinancialCalculator."""
        tr = self.time_ranges
        calculator = FinancialCalculator(self.db, self.settings)
        started_at = time.perf_counter()
        trace_label = f"dashboard-profit:{tr.month_start_ts}:{int(tr.now.timestamp())}"
        logger.info(
            "Dashboard profit stats start: trace=%s month_start_ts=%s now_ts=%s access_token=%s",
            trace_label,
            tr.month_start_ts,
            int(tr.now.timestamp()),
            bool(access_token),
        )
        
        now_ts = int(tr.now.timestamp())
        summary = calculator.get_period_summary(
            tr.month_start_ts,
            now_ts,
            include_fixed_costs=True,
            access_token=access_token,
            trace_label=trace_label,
        )
        
        # Pobierz koszty kampanii Ads (NSP) za biezacy miesiac
        ads_cost = Decimal("0")
        ads_daily = []
        if access_token:
            try:
                from ..allegro_api import get_period_ads_cost
                
                month_start_iso = tr.now.replace(
                    day=1, hour=0, minute=0, second=0, microsecond=0
                ).strftime("%Y-%m-%dT%H:%M:%S") + "+01:00"
                now_iso = tr.now.strftime("%Y-%m-%dT%H:%M:%S") + "+01:00"
                
                ads_result = get_period_ads_cost(
                    access_token, 
                    occurred_at_gte=month_start_iso,
                    occurred_at_lte=now_iso
                )
                if ads_result.get("success"):
                    ads_cost = ads_result["total_cost"]
                    ads_daily = [
                        {"date": d["date"], "amount": float(d["amount"])}
                        for d in ads_result.get("daily_costs", [])
                    ]
            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(f"Blad pobierania kosztow Ads: {e}")
        
        units_sold = self.get_units_sold()

        # Zysk netto po odjeciu kosztow kampanii Ads
        net_profit_with_ads = summary.net_profit - ads_cost
        gross_profit_with_ads = summary.gross_profit - ads_cost

        logger.info(
            "Dashboard profit stats done: trace=%s products_sold=%s returns=%s ads_cost=%s net_profit=%s gross_profit=%s total_elapsed_ms=%.1f",
            trace_label,
            summary.products_sold,
            summary.returns_count,
            ads_cost,
            net_profit_with_ads,
            gross_profit_with_ads,
            (time.perf_counter() - started_at) * 1000,
        )
        
        return {
            'month': float(net_profit_with_ads),
            'month_before_fixed': float(gross_profit_with_ads),
            'fixed_costs': float(summary.fixed_costs),
            'fixed_costs_list': summary.fixed_costs_list,
            'units_sold': units_sold,
            'units_after_returns': units_sold - summary.returned_qty,
            'products_sold': summary.products_sold,
            'returns_count': summary.returns_count,
            'returned_qty': summary.returned_qty,
            'returns_list': self._with_short_names(summary.returns_list),
            'ads_cost': float(ads_cost),
            'ads_days': len(ads_daily),
            'ads_daily': ads_daily,
        }
    
    def _with_short_names(self, returns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Podmien tytuly ofert w zwrotach na skrocone nazwy produktow."""
        order_ids = [ret['order_id'] for ret in returns]
        if not order_ids:
            return returns
        names: Dict[tuple, set] = {}
        for item in self.db.query(OrderProduct).filter(
            OrderProduct.order_id.in_(order_ids),
            OrderProduct.product_size_id.isnot(None),
        ):
            names.setdefault((item.order_id, item.name), set()).add(
                size_short_name(item.product_size)
            )

        def short(order_id, title):
            # Jeden tytul moze oznaczac kilka wariantow - wtedy zostaje tytul
            found = names.get((order_id, title), set())
            return next(iter(found)) if len(found) == 1 else title

        return [
            {
                **ret,
                'items': [
                    {**item, 'name': short(ret['order_id'], item['name'])}
                    for item in ret['items']
                ],
            }
            for ret in returns
        ]

    def get_inventory_stats(self) -> InventoryStats:
        """Pobiera statystyki magazynowe."""
        total_products = self.db.query(Product).count()
        total_stock = self.db.query(func.sum(ProductSize.quantity)).scalar() or 0
        out_of_stock = self.db.query(ProductSize).filter(ProductSize.quantity == 0).count()
        
        # Niski stan (1-2 szt.)
        low_stock_query = self.db.query(ProductSize, Product)\
            .join(Product)\
            .filter(ProductSize.quantity > 0, ProductSize.quantity <= 2)\
            .order_by(ProductSize.quantity.asc())\
            .limit(10)\
            .all()
        
        low_stock_items = [
            {
                'quantity': size.quantity,
                'product_id': product.id,
                'short_name': size_short_name(size),
            }
            for size, product in low_stock_query
        ]
        
        return InventoryStats(
            total_products=total_products,
            total_stock=total_stock,
            out_of_stock=out_of_stock,
            low_stock_items=low_stock_items
        )
    
    def get_allegro_stats(self) -> AllegroStats:
        """Pobiera statystyki ofert Allegro."""
        total_offers = self.db.query(AllegroOffer).filter(
            AllegroOffer.publication_status == 'ACTIVE'
        ).count()
        
        unlinked_offers = self.db.query(AllegroOffer).filter(
            AllegroOffer.publication_status == 'ACTIVE',
            AllegroOffer.product_size_id.is_(None),
            AllegroOffer.product_id.is_(None)
        ).count()
        
        return AllegroStats(
            total_offers=total_offers,
            unlinked_offers=unlinked_offers
        )
    
    def get_promo_stats(self) -> PromoStats:
        """
        Pobiera statystyki wyrozien Allegro.
        
        Uzywa serwisu allegro_promotions do pobrania danych z API.
        """
        try:
            from ..services.allegro_promotions import get_promotions_summary
            
            summary = get_promotions_summary()
            
            if summary.error:
                return PromoStats(error=summary.error)
            
            renewing_tomorrow_list = [
                {
                    'offer_id': p.offer_id,
                    'offer_name': p.offer_name[:50],
                    'package_name': p.package_name,
                    'estimated_cost': p.estimated_cost,
                }
                for p in summary.renewing_tomorrow
            ]
            
            # Pelna lista aktywnych wyrozien
            active_promotions_list = [
                {
                    'offer_id': p.offer_id,
                    'offer_name': p.offer_name[:60],
                    'package_name': p.package_name,
                    'estimated_cost': p.estimated_cost,
                    'next_cycle_date': p.next_cycle_date.strftime('%Y-%m-%d %H:%M') if p.next_cycle_date else None,
                    'will_renew': p.will_renew,
                    'days_to_renewal': p.days_to_renewal,
                }
                for p in summary.promotions
            ]
            
            return PromoStats(
                active_count=summary.active_count,
                renewing_tomorrow_count=len(summary.renewing_tomorrow),
                estimated_monthly_cost=summary.total_estimated_monthly_cost,
                renewing_tomorrow=renewing_tomorrow_list,
                active_promotions=active_promotions_list,
            )
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Blad pobierania promo stats: {e}")
            return PromoStats(error=str(e))
    
    def get_latest_orders(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Pobiera ostatnie zamowienia."""
        latest_orders_query = self.db.query(Order)\
            .options(joinedload(Order.products))\
            .order_by(desc(Order.date_add))\
            .limit(limit)\
            .all()
        
        return [
            {
                'order_id': order.order_id,
                'customer_name': order.customer_name,
                'date_add': order.date_add,
                'delivery_package_nr': order.delivery_package_nr,
                'products_count': len(order.products) if order.products else 0,
                'product_names': [
                    size_short_name(p.product_size) if p.product_size else (p.name or 'Produkt')
                    for p in order.products[:2]
                ],
            }
            for order in latest_orders_query
        ]
    
    def get_latest_deliveries(self, limit: int = 5) -> List[Dict[str, Any]]:
        """Pobiera ostatnie dostawy (zgrupowane po dacie/fakturze)."""
        delivery_groups = self.db.query(
            PurchaseBatch.purchase_date,
            PurchaseBatch.invoice_number,
            PurchaseBatch.supplier,
            func.count(PurchaseBatch.id).label('batch_count'),
            func.sum(PurchaseBatch.quantity).label('total_quantity'),
            func.sum(PurchaseBatch.quantity * PurchaseBatch.price).label('total_value')
        )\
        .group_by(PurchaseBatch.purchase_date, PurchaseBatch.invoice_number, PurchaseBatch.supplier)\
        .order_by(desc(PurchaseBatch.purchase_date))\
        .limit(limit)\
        .all()
        
        latest_deliveries = []
        for date, invoice, supplier, batch_count, total_qty, total_value in delivery_groups:
            if not total_qty or total_qty == 0 or not total_value or total_value == 0:
                continue
            if not date or date == '0000-00-00':
                continue
            
            # Szczegoly produktow w dostawie
            products_in_delivery = self.db.query(PurchaseBatch, Product)\
                .join(Product)\
                .filter(
                    PurchaseBatch.purchase_date == date,
                    PurchaseBatch.invoice_number == invoice,
                    PurchaseBatch.supplier == supplier
                )\
                .all()
            
            product_details = [
                {
                    'product_id': product.id,
                    'name': short_product_name(
                        product.category, product.series, product.color, batch.size,
                        fallback=product.name,
                    ),
                    'quantity': batch.quantity,
                    'price': batch.price,
                    'value': batch.quantity * batch.price
                }
                for batch, product in products_in_delivery
            ]
            
            latest_deliveries.append({
                'purchase_date': date,
                'invoice_number': invoice,
                'supplier': supplier,
                'batch_count': batch_count,
                'total_quantity': total_qty,
                'total_value': total_value,
                'products': product_details,
            })
        
        return latest_deliveries
    
    def get_bestsellers(
        self, 
        from_timestamp: Optional[int] = None, 
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Pobiera najlepiej sprzedajace sie produkty.
        
        Grupuje po product_size_id (konkretny wariant: seria/kolor/rozmiar)
        zamiast po nazwie zamowienia, bo oferty wariantowe Allegro maja
        ta sama nazwe dla wszystkich wariantow.
        """
        date_filter = []
        if from_timestamp:
            date_filter.append(Order.date_add >= from_timestamp)

        items = []

        # --- 1. Dopasowane produkty (product_size_id != NULL) ---
        matched_q = self.db.query(
            OrderProduct.product_size_id,
            func.sum(OrderProduct.quantity).label('total_qty'),
            func.sum(OrderProduct.price_brutto * OrderProduct.quantity).label('total_revenue'),
            func.count(func.distinct(OrderProduct.order_id)).label('order_count')
        ).join(Order).filter(
            OrderProduct.product_size_id.isnot(None),
            self._sold_order_clause(),
            *date_filter
        ).group_by(OrderProduct.product_size_id).all()

        for ps_id, qty, revenue, order_cnt in matched_q:
            ps = self.db.query(ProductSize).filter(ProductSize.id == ps_id).first()
            if not ps:
                continue
            prod = self.db.query(Product).filter(Product.id == ps.product_id).first()
            product_id = ps.product_id
            short_name = size_short_name(ps)

            items.append({
                'name': f"{prod.name} {ps.size}" if prod else short_name,
                'short_name': short_name,
                'ean': ps.barcode,
                'quantity': int(qty or 0),
                'revenue': float(revenue or 0),
                'orders': int(order_cnt or 0),
                'product_id': product_id,
            })

        # --- 2. Niedopasowane produkty (product_size_id IS NULL) ---
        unmatched_q = self.db.query(
            OrderProduct.name.label('order_name'),
            OrderProduct.ean,
            func.sum(OrderProduct.quantity).label('total_qty'),
            func.sum(OrderProduct.price_brutto * OrderProduct.quantity).label('total_revenue'),
            func.count(func.distinct(OrderProduct.order_id)).label('order_count')
        ).join(Order).filter(
            OrderProduct.product_size_id.is_(None),
            self._sold_order_clause(),
            *date_filter
        ).group_by(OrderProduct.name, OrderProduct.ean).all()

        for order_name, ean, qty, revenue, order_cnt in unmatched_q:
            items.append({
                'name': order_name or 'Brak nazwy',
                'short_name': (order_name or 'Brak nazwy')[:40],
                'ean': ean,
                'quantity': int(qty or 0),
                'revenue': float(revenue or 0),
                'orders': int(order_cnt or 0),
                'product_id': None,
            })

        # Sortuj po ilosci i zwroc top N
        items.sort(key=lambda x: x['quantity'], reverse=True)
        return items[:limit]
    
    def _resolve_product_info(
        self, 
        order_name: str, 
        ean: Optional[str]
    ) -> tuple:
        """Rozwiazuje informacje o produkcie na podstawie nazwy/EAN."""
        product_id = None
        series = None
        color = None
        size = None
        
        # 1. Szukaj przez barcode/EAN
        if ean:
            ps = find_size_by_code(self.db, ean)
            if ps:
                product_id = ps.product_id
                size = ps.size
                prod = self.db.query(Product).filter(Product.id == ps.product_id).first()
                if prod:
                    series = prod.series
                    color = prod.color
        
        # 2. Fallback: znajdz auction_id i szukaj przez AllegroOffer
        if not product_id:
            op_with_auction = self.db.query(OrderProduct.auction_id)\
                .filter(OrderProduct.name == order_name, OrderProduct.ean == ean)\
                .filter(OrderProduct.auction_id.isnot(None))\
                .first()
            
            if op_with_auction and op_with_auction.auction_id:
                offer = self.db.query(AllegroOffer).filter(
                    AllegroOffer.offer_id == op_with_auction.auction_id
                ).first()
                if offer and offer.product_size_id:
                    ps = self.db.query(ProductSize).filter(ProductSize.id == offer.product_size_id).first()
                    if ps:
                        product_id = ps.product_id
                        size = ps.size
                        prod = self.db.query(Product).filter(Product.id == ps.product_id).first()
                        if prod:
                            series = prod.series
                            color = prod.color
                elif offer and offer.product_id:
                    product_id = offer.product_id
                    prod = self.db.query(Product).filter(Product.id == offer.product_id).first()
                    if prod:
                        series = prod.series
                        color = prod.color
        
        return product_id, series, color, size
    
    def get_slow_movers(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Pobiera wolnoobrotowe produkty (duzy stan, mala sprzedaz)."""
        tr = self.time_ranges
        
        # Subquery: sprzedaz w tym miesiacu per EAN
        recent_sales_subq = self.db.query(
            OrderProduct.ean,
            func.sum(OrderProduct.quantity).label('sold_qty')
        ).join(Order)\
        .filter(
            Order.date_add >= tr.month_start_ts,
            self._sold_order_clause(),
        )\
        .group_by(OrderProduct.ean)\
        .subquery()
        
        slow_movers = self.db.query(
            ProductSize,
            Product,
            func.coalesce(recent_sales_subq.c.sold_qty, 0).label('sold_30d')
        ).join(Product, Product.id == ProductSize.product_id)\
        .outerjoin(recent_sales_subq, ProductSize.barcode == recent_sales_subq.c.ean)\
        .filter(
            ProductSize.quantity >= 5,
            func.coalesce(recent_sales_subq.c.sold_qty, 0) < 2
        )\
        .order_by(ProductSize.quantity.desc())\
        .limit(limit)\
        .all()
        
        return [
            {
                'product_id': product.id,
                'name': size_short_name(size),
                'stock': size.quantity,
                'sold_30d': int(sold)
            }
            for size, product, sold in slow_movers
        ]
    
    def _paid_order_filter(self):
        return or_(
            Order.payment_done > 0,
            Order.payment_method_cod.is_(True),
        )

    def _completed_return_order_ids(self):
        return select(Return.order_id).where(Return.status == 'completed').distinct()

    def _day_bucket_expr(self):
        if is_postgres():
            return func.to_char(func.to_timestamp(Order.date_add), 'YYYY-MM-DD')
        return func.strftime('%Y-%m-%d', func.datetime(Order.date_add, 'unixepoch'))

    def _month_bucket_expr(self):
        if is_postgres():
            return func.to_char(func.to_timestamp(Order.date_add), 'YYYY-MM')
        return func.strftime('%Y-%m', func.datetime(Order.date_add, 'unixepoch'))

    @staticmethod
    def _format_day_label(day_key: str) -> str:
        year, month, day = day_key.split('-')
        return f"{day}.{month}.{year}"

    @staticmethod
    def _format_month_label(month_key: str) -> str:
        year, month = month_key.split('-')
        return f"{MONTH_NAMES[int(month) - 1]} {year}"

    @staticmethod
    def _label_with_egzekwo(label: str, tie_count: int) -> str:
        if tie_count > 1:
            return f"{label} ({tie_count})"
        return label

    @classmethod
    def _resolve_tied_record(
        cls,
        rows: List[tuple[str, Any]],
        format_key,
    ) -> tuple[Optional[str], Any]:
        """Wybiera rekord: max wartosc, najblizsza data/miesiac w przeszlosci, (N) przy remisie."""
        valid = [(key, value) for key, value in rows if key and value is not None and value > 0]
        if not valid:
            return None, 0

        max_value = max(value for _, value in valid)
        tied = [item for item in valid if item[1] == max_value]
        tied.sort(key=lambda item: item[0], reverse=True)
        nearest_key, best_value = tied[0]
        label = cls._label_with_egzekwo(format_key(nearest_key), len(tied))
        return label, best_value

    def get_sales_records(self) -> SalesRecordsStats:
        """Pobiera rekordy sprzedazy dziennej i miesiecznej oraz najlepszy miesiac zysku.

        Zysk miesiecy jest przed kosztami stalymi i Ads (nie mamy ich historii).
        """
        return_ids = self._completed_return_order_ids()
        day_bucket = self._day_bucket_expr()
        month_bucket = self._month_bucket_expr()

        def base_filters():
            return (
                Order.date_add.isnot(None),
                self._sold_order_clause(),
            )

        daily_rows = self.db.query(
            day_bucket.label('day_key'),
            func.sum(OrderProduct.quantity).label('qty'),
        ).join(
            Order, Order.order_id == OrderProduct.order_id
        ).filter(
            *base_filters()
        ).group_by(
            day_bucket
        ).all()

        monthly_rows = self.db.query(
            month_bucket.label('month_key'),
            func.sum(OrderProduct.quantity).label('qty'),
        ).join(
            Order, Order.order_id == OrderProduct.order_id
        ).filter(
            *base_filters()
        ).group_by(
            month_bucket
        ).all()

        profit_rows = self.db.query(
            month_bucket.label('month_key'),
            func.sum(Order.real_profit_amount).label('profit'),
        ).filter(
            Order.date_add.isnot(None),
            Order.real_profit_amount.isnot(None),
            self._paid_order_filter(),
            ~Order.order_id.in_(return_ids),
            self._sold_order_clause(),
        ).group_by(
            month_bucket
        ).all()

        monthly_profit = {row.month_key: float(row.profit or 0) for row in profit_rows}
        calculator = FinancialCalculator(self.db, self.settings)
        for partial in load_partial_returns(self.db).values():
            breakdown = calculator.get_cached_order_profit(partial.order)
            if breakdown is None:
                continue
            month = datetime.fromtimestamp(partial.order.date_add).strftime('%Y-%m')
            monthly_profit[month] = monthly_profit.get(month, 0.0) + float(
                partial.adjust(breakdown).profit
            )

        daily_date, daily_quantity = self._resolve_tied_record(
            [(row.day_key, int(row.qty or 0)) for row in daily_rows],
            self._format_day_label,
        )
        monthly_label, monthly_quantity = self._resolve_tied_record(
            [(row.month_key, int(row.qty or 0)) for row in monthly_rows],
            self._format_month_label,
        )
        max_profit_month, max_profit_amount = self._resolve_tied_record(
            list(monthly_profit.items()),
            self._format_month_label,
        )

        return SalesRecordsStats(
            daily_date=daily_date,
            daily_quantity=int(daily_quantity or 0),
            monthly_label=monthly_label,
            monthly_quantity=int(monthly_quantity or 0),
            max_profit_amount=float(max_profit_amount or 0),
            max_profit_month=max_profit_month,
        )

    def get_trends(self) -> TrendStats:
        """Pobiera trendy (porownanie z poprzednim tygodniem)."""
        tr = self.time_ranges
        
        prev_week_orders = self.db.query(Order).filter(
            Order.date_add >= tr.prev_week_start_ts,
            Order.date_add < tr.week_start_ts,
            self._countable_order_clause(),
        ).count()
        
        prev_week_revenue = self.db.query(
            func.sum(OrderProduct.price_brutto * OrderProduct.quantity)
        ).join(Order).filter(
            Order.date_add >= tr.prev_week_start_ts,
            Order.date_add < tr.week_start_ts,
            self._countable_order_clause(),
        ).scalar() or 0
        
        # Biezacy tydzien
        current_week_orders = self.db.query(Order).filter(
            Order.date_add >= tr.week_start_ts,
            self._countable_order_clause(),
        ).count()
        
        current_week_revenue = self.db.query(
            func.sum(OrderProduct.price_brutto * OrderProduct.quantity)
        ).join(Order).filter(
            Order.date_add >= tr.week_start_ts,
            self._countable_order_clause(),
        ).scalar() or 0
        
        orders_change = ((current_week_orders - prev_week_orders) / max(prev_week_orders, 1)) * 100
        revenue_change = ((float(current_week_revenue) - float(prev_week_revenue)) / max(float(prev_week_revenue), 1)) * 100
        
        return TrendStats(
            orders_change=round(orders_change, 1),
            revenue_change=round(revenue_change, 1),
            prev_week_orders=prev_week_orders,
            prev_week_revenue=float(prev_week_revenue)
        )
    
    def get_recent_activity(
        self, 
        latest_orders: List[Dict], 
        latest_deliveries: List[Dict],
        url_for_func: Any,
        limit: int = 8
    ) -> List[Dict[str, Any]]:
        """Buduje liste ostatnich aktywnosci."""
        activities = []
        now = self.time_ranges.now
        
        # Zamowienia
        for order in latest_orders[:5]:
            if order['date_add']:
                order_date = datetime.fromtimestamp(order['date_add'])
                products_str = ", ".join(order['product_names'])
                if order['products_count'] > 2:
                    products_str += f" +{order['products_count'] - 2}"
                activities.append({
                    'type': 'order',
                    'icon': 'bi-cart-check',
                    'color': 'success',
                    'title': f'Nowe zamowienie #{order["order_id"][-6:]}',
                    'description': f'{order["customer_name"] or "Klient"}: {products_str}',
                    'timestamp': order_date,
                    'link': url_for_func('orders.order_detail', order_id=order['order_id'])
                })
        
        # Dostawy
        for delivery in latest_deliveries[:3]:
            try:
                batch_date = datetime.strptime(delivery['purchase_date'], '%Y-%m-%d')
            except (TypeError, ValueError):
                batch_date = now
            
            title_suffix = delivery['supplier'] or delivery['invoice_number'] or f"{delivery['total_quantity']} szt."
            
            activities.append({
                'type': 'delivery',
                'icon': 'bi-box-seam',
                'color': 'info',
                'title': f'Dostawa: {title_suffix}',
                'description': f'{delivery["total_quantity"]} szt. za {delivery["total_value"]:.2f} zl ({delivery["batch_count"]} modeli)',
                'timestamp': batch_date,
                'link': url_for_func('products.items')
            })
        
        activities.sort(key=lambda x: x['timestamp'], reverse=True)
        return activities[:limit]
    
    def get_fast_dashboard(self) -> Dict[str, Any]:
        """
        Pobiera szybkie dane dashboardu (tylko zapytania do bazy, bez API).
        
        Ciezkie sekcje (profit, promotions, bestsellers, slow_movers, trends)
        sa ladowane asynchronicznie przez endpoint /api/dashboard/heavy.
        """
        order_stats = self.get_order_stats()
        revenue_stats = self.get_revenue_stats()
        inventory_stats = self.get_inventory_stats()
        allegro_stats = self.get_allegro_stats()
        
        latest_orders = self.get_latest_orders(10)
        latest_deliveries = self.get_latest_deliveries(5)
        sales_records = self.get_sales_records()
        
        return {
            'orders': {
                'today': order_stats.today,
                'week': order_stats.week,
                'month': order_stats.month,
                'month_daily_avg': order_stats.month_daily_avg,
            },
            'revenue': {
                'today': revenue_stats.today,
                'week': revenue_stats.week,
                'month': revenue_stats.month,
            },
            'profit': None,  # ladowane asynchronicznie
            'current_month_name': self.time_ranges.current_month_name,
            'inventory': {
                'total_products': inventory_stats.total_products,
                'total_stock': inventory_stats.total_stock,
                'out_of_stock': inventory_stats.out_of_stock,
                'low_stock_items': inventory_stats.low_stock_items,
            },
            'allegro': {
                'total_offers': allegro_stats.total_offers,
                'unlinked_offers': allegro_stats.unlinked_offers,
            },
            'sales_records': {
                'daily_date': sales_records.daily_date,
                'daily_quantity': sales_records.daily_quantity,
                'monthly_label': sales_records.monthly_label,
                'monthly_quantity': sales_records.monthly_quantity,
                'max_profit_amount': sales_records.max_profit_amount,
                'max_profit_month': sales_records.max_profit_month,
            },
            'promotions': None,  # ladowane asynchronicznie
            'latest_orders': latest_orders,
            'latest_deliveries': latest_deliveries,
            'bestsellers': None,  # ladowane asynchronicznie
            'slow_moving': None,  # ladowane asynchronicznie
            'trends': None,  # ladowane asynchronicznie
        }
    
    def get_heavy_dashboard(self, access_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Pobiera ciezkie dane dashboardu (API + zlozone zapytania).
        
        Wywolywane asynchronicznie z frontendu.
        """
        profit_stats = self.get_profit_stats(access_token)
        promo_stats = self.get_promo_stats()
        trends = self.get_trends()
        
        bestsellers_all = self.get_bestsellers(limit=10)
        bestsellers_month = self.get_bestsellers(self.time_ranges.month_start_ts, limit=10)
        bestsellers_week = self.get_bestsellers(self.time_ranges.week_start_ts, limit=5)
        
        slow_moving = self.get_slow_movers(10)
        
        return {
            'profit': profit_stats,
            'promotions': {
                'active_count': promo_stats.active_count,
                'renewing_tomorrow_count': promo_stats.renewing_tomorrow_count,
                'estimated_monthly_cost': promo_stats.estimated_monthly_cost,
                'renewing_tomorrow': promo_stats.renewing_tomorrow,
                'active_promotions': promo_stats.active_promotions,
                'error': promo_stats.error,
            },
            'bestsellers': {
                'all_time': bestsellers_all,
                'month': bestsellers_month,
                'week': bestsellers_week,
            },
            'slow_moving': slow_moving,
            'trends': {
                'orders_change': trends.orders_change,
                'revenue_change': trends.revenue_change,
                'prev_week_orders': trends.prev_week_orders,
                'prev_week_revenue': trends.prev_week_revenue,
            },
        }

    def get_full_dashboard(self, access_token: Optional[str] = None) -> Dict[str, Any]:
        """
        Pobiera kompletne dane dashboardu.
        
        Args:
            access_token: Token Allegro do pobierania oplat
            
        Returns:
            Slownik z wszystkimi danymi dashboardu
        """
        order_stats = self.get_order_stats()
        revenue_stats = self.get_revenue_stats()
        profit_stats = self.get_profit_stats(access_token)
        inventory_stats = self.get_inventory_stats()
        allegro_stats = self.get_allegro_stats()
        promo_stats = self.get_promo_stats()
        trends = self.get_trends()
        
        latest_orders = self.get_latest_orders(10)
        latest_deliveries = self.get_latest_deliveries(5)
        
        bestsellers_all = self.get_bestsellers(limit=10)
        bestsellers_month = self.get_bestsellers(self.time_ranges.month_start_ts, limit=10)
        bestsellers_week = self.get_bestsellers(self.time_ranges.week_start_ts, limit=5)
        
        slow_moving = self.get_slow_movers(10)
        sales_records = self.get_sales_records()
        
        return {
            'orders': {
                'today': order_stats.today,
                'week': order_stats.week,
                'month': order_stats.month,
                'month_daily_avg': order_stats.month_daily_avg,
            },
            'revenue': {
                'today': revenue_stats.today,
                'week': revenue_stats.week,
                'month': revenue_stats.month,
            },
            'profit': profit_stats,
            'current_month_name': self.time_ranges.current_month_name,
            'inventory': {
                'total_products': inventory_stats.total_products,
                'total_stock': inventory_stats.total_stock,
                'out_of_stock': inventory_stats.out_of_stock,
                'low_stock_items': inventory_stats.low_stock_items,
            },
            'allegro': {
                'total_offers': allegro_stats.total_offers,
                'unlinked_offers': allegro_stats.unlinked_offers,
            },
            'sales_records': {
                'daily_date': sales_records.daily_date,
                'daily_quantity': sales_records.daily_quantity,
                'monthly_label': sales_records.monthly_label,
                'monthly_quantity': sales_records.monthly_quantity,
                'max_profit_amount': sales_records.max_profit_amount,
                'max_profit_month': sales_records.max_profit_month,
            },
            'promotions': {
                'active_count': promo_stats.active_count,
                'renewing_tomorrow_count': promo_stats.renewing_tomorrow_count,
                'estimated_monthly_cost': promo_stats.estimated_monthly_cost,
                'renewing_tomorrow': promo_stats.renewing_tomorrow,
                'active_promotions': promo_stats.active_promotions,
                'error': promo_stats.error,
            },
            'latest_orders': latest_orders,
            'latest_deliveries': latest_deliveries,
            'bestsellers': {
                'all_time': bestsellers_all,
                'month': bestsellers_month,
                'week': bestsellers_week,
            },
            'slow_moving': slow_moving,
            'trends': {
                'orders_change': trends.orders_change,
                'revenue_change': trends.revenue_change,
                'prev_week_orders': trends.prev_week_orders,
                'prev_week_revenue': trends.prev_week_revenue,
            },
        }
