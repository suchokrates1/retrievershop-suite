"""
OrderDetailBuilder - serwis budujacy szczegoly zamowienia.

Wyodrebniony z orders.py dla lepszej czytelnosci i testowalnosci.
Deleguje kalkulacje finansowe do FinancialCalculator (domain/financial.py).
"""
import json
import logging
from decimal import Decimal
from typing import Optional

from sqlalchemy import desc

from ..domain.financial import FinancialCalculator
from ..domain.product_codes import find_size_by_code
from ..models.allegro import AllegroOffer
from ..models.orders import Order, OrderStatusLog
from ..models.products import ProductSize
from ..models.returns import Return, ReturnStatusLog
from ..settings_store import settings_store
from ..status_config import get_status_display
from .return_core import find_return, order_package_never_shipped


logger = logging.getLogger(__name__)


# Statusy wysylki z ikonami i opisami
SHIPPING_STAGES = [
    ("pobrano", "Pobrano", "download", "Zamowienie pobrane z Allegro"),
    ("nieoplacone", "Nieopłacone", "credit-card", "Oczekiwanie na potwierdzenie płatności"),
    ("wydrukowano", "Wydrukowano", "printer", "Etykieta wydrukowana"),
    ("spakowano", "Spakowano", "box", "Zeskanowano etykiete + EAN"),
    ("wyslano", "Wysłano", "truck", "Kurier potwierdzil odbior"),
    ("dostarczono", "Dostarczone", "package", "Paczka dostarczona"),
]

# Statusy zwrotu z ikonami
RETURN_STAGES = [
    ("pending", "Zgloszono", "alert-circle", "Klient zglosil zwrot"),
    ("in_transit", "W drodze", "truck", "Paczka zwrotna w transporcie"),
    ("delivered", "Odebrano", "package", "Paczka zwrotna odebrana"),
    ("completed", "Zakonczono", "check-circle", "Zwrot rozliczony"),
]

RETURN_STATUS_MAP = {
    "pending": ("Zgloszono zwrot", "bg-warning text-dark"),
    "in_transit": ("Paczka zwrotna w drodze", "bg-info"),
    "delivered": ("Paczka zwrotna odebrana", "bg-primary"),
    "not_collected": ("Nie odebrano - wróciło do nadawcy", "bg-warning text-dark"),
    "completed": ("Zwrot zakonczony", "bg-success"),
    "cancelled": ("Zwrot anulowany", "bg-secondary"),
}


class OrderDetailBuilder:
    """Serwis budujacy szczegoly zamowienia."""
    
    def __init__(self, db_session):
        self.db = db_session
        self._calculator = FinancialCalculator(db_session, settings_store)
    
    def build_products_list(self, order: Order) -> list[dict]:
        """Buduj liste produktow z powiazaniami do magazynu."""
        products = []
        for op in order.products:
            warehouse_product = None
            ps = None
            
            # 1. Najpierw probuj po product_size_id (najnowsze FK)
            if op.product_size_id:
                ps = self.db.query(ProductSize).filter(
                    ProductSize.id == op.product_size_id
                ).first()
            
            # 2. Potem probuj po EAN
            if not ps and op.ean:
                ps = find_size_by_code(self.db, op.ean)
            
            # 3. Jesli nie znaleziono, probuj przez auction_id -> AllegroOffer
            # Pozycje bez pewnego dopasowania maja wygladac na niepowiazane.
            if not ps and op.auction_id and op.match_source is None:
                allegro_offer = self.db.query(AllegroOffer).filter(
                    AllegroOffer.offer_id == op.auction_id
                ).first()
                if allegro_offer and allegro_offer.product_size_id:
                    ps = self.db.query(ProductSize).filter(
                        ProductSize.id == allegro_offer.product_size_id
                    ).first()
            
            if ps:
                warehouse_product = {
                    "id": ps.product_id,
                    "product_size_id": ps.id,
                    "name": ps.product.name if ps.product else None,
                    "color": ps.product.color if ps.product else None,
                    "size": ps.size,
                    "quantity_in_stock": ps.quantity,
                }
            
            products.append({
                "id": op.id,
                "name": op.name,
                "sku": op.sku,
                "ean": op.ean,
                "quantity": op.quantity,
                "price_brutto": op.price_brutto,
                "attributes": op.attributes,
                "auction_id": op.auction_id,
                "warehouse_product": warehouse_product,
            })
        
        return products
    
    def fetch_billing_data(
        self, 
        order: Order, 
        sale_price: Decimal
    ) -> dict:
        """
        Pobierz dane billingowe (Allegro API / WooPayments + InPost).
        
        Returns:
            dict z kluczami: commission, promoted_commission, is_promoted_sale,
            promotion_type, listing_fee, shipping_fee, promo_fee,
            other_fees, billing_data_available, billing_entries, fee_details,
            estimated_shipping, fee_platform
        """
        from ..domain.order_platform import is_allegro_order, is_woo_order

        result = {
            "commission": Decimal("0"),
            "promoted_commission": Decimal("0"),
            "is_promoted_sale": False,
            "promotion_type": None,
            "listing_fee": Decimal("0"),
            "shipping_fee": Decimal("0"),
            "promo_fee": Decimal("0"),
            "other_fees": Decimal("0"),
            "campaign_bonus": Decimal("0"),
            "billing_data_available": False,
            "billing_entries": [],
            "fee_details": [],
            "estimated_shipping": None,
            "fee_platform": "allegro",
            "payment_fee_source": None,
            "shipping_source": None,
        }

        manual_fees = FinancialCalculator.get_manual_order_fees(order)
        if manual_fees is not None:
            result["commission"] = manual_fees
            result["billing_data_available"] = True
            result["fee_platform"] = "manual"
            return result

        if is_woo_order(order):
            result["fee_platform"] = "woocommerce"
            try:
                snapshot = self._calculator._resolve_woo_fee_snapshot(sale_price, order)
                result["commission"] = Decimal(str(snapshot.get("payment_fees") or 0))
                result["shipping_fee"] = Decimal(str(snapshot.get("shipping_cost") or 0))
                result["billing_data_available"] = True
                result["payment_fee_source"] = snapshot.get("payment_fee_source")
                result["shipping_source"] = snapshot.get("shipping_source")
                if snapshot.get("shipping_estimated"):
                    result["estimated_shipping"] = {
                        "estimated_cost": result["shipping_fee"],
                        "source": snapshot.get("shipping_source") or "estimated",
                    }
                result["fee_details"] = [
                    {
                        "name": "Operator platnosci",
                        "amount": float(result["commission"]),
                        "source": snapshot.get("payment_fee_source"),
                    },
                    {
                        "name": "InPost (sprzedawca)",
                        "amount": float(result["shipping_fee"]),
                        "source": snapshot.get("shipping_source"),
                    },
                ]
            except Exception as e:
                logger.warning(
                    "Blad Woo fee snapshot dla %s: %s", order.order_id, e
                )
                from ..woocommerce_api.payments import estimate_woo_payment_fee
                from ..domain.shop_shipping import estimate_shop_shipping_cost

                result["commission"] = estimate_woo_payment_fee(
                    sale_price, order.payment_method
                )
                ship = estimate_shop_shipping_cost(order)
                result["shipping_fee"] = ship["cost"]
                result["billing_data_available"] = True
                result["estimated_shipping"] = ship
            return result
        
        if not is_allegro_order(order):
            result["fee_platform"] = "other"
            result["billing_data_available"] = True
            return result

        try:
            access_token = settings_store.get("ALLEGRO_ACCESS_TOKEN")
            allegro_order_id = order.external_order_id
            
            if access_token and allegro_order_id:
                from ..allegro_api import get_order_billing_summary
                
                billing_summary = get_order_billing_summary(
                    access_token, 
                    allegro_order_id,
                    delivery_method=order.delivery_method,
                    order_value=sale_price
                )
                
                if billing_summary.get("success"):
                    result["commission"] = billing_summary["commission"]
                    result["promoted_commission"] = billing_summary.get("promoted_commission", Decimal("0"))
                    result["is_promoted_sale"] = billing_summary.get("is_promoted_sale", False)
                    result["promotion_type"] = billing_summary.get("promotion_type")
                    result["listing_fee"] = billing_summary["listing_fee"]
                    result["shipping_fee"] = billing_summary["shipping_fee"]
                    result["promo_fee"] = billing_summary["promo_fee"]
                    result["other_fees"] = billing_summary["other_fees"]
                    result["campaign_bonus"] = billing_summary.get("campaign_bonus", Decimal("0"))
                    result["billing_entries"] = billing_summary["entries"]
                    result["fee_details"] = billing_summary.get("fee_details", [])
                    result["estimated_shipping"] = billing_summary.get("estimated_shipping")
                    result["billing_data_available"] = True
                    
                    # Jesli koszt wysylki jest szacowany, uzyj go
                    if result["shipping_fee"] == Decimal("0") and billing_summary.get("shipping_fee_estimated"):
                        result["shipping_fee"] = billing_summary["shipping_fee_estimated"]
                    
                    logger.info(
                        f"Pobrano dane billingowe dla zamowienia {order.order_id} "
                        f"(Allegro: {allegro_order_id}): prowizja={result['commission']}, "
                        f"wysylka={result['shipping_fee']}, promowane={result['is_promoted_sale']}"
                    )
                else:
                    logger.warning(
                        f"Nie udalo sie pobrac danych billingowych dla {order.order_id}: "
                        f"{billing_summary.get('error')}"
                    )
        except Exception as e:
            logger.warning(f"Blad podczas pobierania danych billingowych dla {order.order_id}: {e}")
        
        # Fallback - szacunki Allegro
        if not result["billing_data_available"]:
            result["commission"] = sale_price * Decimal("0.123")  # 12.3%
        
        return result
    
    def calculate_purchase_cost(self, order: Order) -> tuple[Decimal, bool]:
        """Oblicz koszt zakupu produktow w zamowieniu (delegacja do FinancialCalculator).

        Zwraca (koszt, czy_w_pelni_realny). "Realny" = policzony z faktycznej
        ceny partii FIFO zdjetej przy wysylce (Sale.purchase_cost), a nie z
        szacunku opartego o cene najnowszej dostawy (patrz
        FinancialCalculator.get_purchase_cost_for_order).
        """
        return self._calculator.get_purchase_cost_for_order(
            order.order_id, with_source=True
        )
    
    def build_status_history(self, order_id: str) -> tuple[list[dict], dict]:
        """
        Buduj historie statusow zamowienia.
        
        Returns:
            tuple: (status_history, current_status)
        """
        status_logs = (
            self.db.query(OrderStatusLog)
            .filter(OrderStatusLog.order_id == order_id)
            .order_by(desc(OrderStatusLog.timestamp), desc(OrderStatusLog.id))
            .all()
        )
        
        status_history = []
        seen_statuses = set()
        
        for log in status_logs:
            if log.status in seen_statuses:
                continue
            seen_statuses.add(log.status)
            
            status_text, status_class = get_status_display(log.status)
            status_history.append({
                "status": log.status,
                "status_text": status_text,
                "status_class": status_class,
                "timestamp": log.timestamp,
                "tracking_number": log.tracking_number,
                "courier_code": log.courier_code,
                "notes": log.notes,
            })
        
        current_status = status_history[0] if status_history else {
                "status": "pobrano",
                "status_text": "Pobrano",
                "status_class": "bg-light text-dark",
        }
        
        return status_history, current_status
    
    def get_current_stage_index(self, current_status: dict) -> int:
        """Zwroc indeks aktualnego etapu wysylki."""
        current_stage_key = current_status.get("status", "pobrano")
        stage_keys = [s[0] for s in SHIPPING_STAGES]
        
        if current_stage_key in stage_keys:
            return stage_keys.index(current_stage_key)
        return -1
    
    def _order_returns(self, order_id: str) -> list[dict]:
        """Zwroty zamowienia do wyboru na karcie."""
        rows = self.db.query(Return).filter(
            Return.order_id == order_id, Return.status != "cancelled"
        ).order_by(Return.id)
        return [
            {
                "id": row.id,
                "status_text": RETURN_STATUS_MAP.get(row.status, (row.status, ""))[0],
                "refund_processed": row.refund_processed,
            }
            for row in rows
        ]

    def build_return_info(self, order_id: str, return_id: Optional[int] = None) -> tuple[Optional[dict], list[dict], int]:
        """
        Buduj informacje o zwrocie dla zamowienia.
        
        Returns:
            tuple: (return_info, return_status_history, return_stage_index)
        """
        active_return = find_return(self.db, order_id, return_id)
        if not active_return or active_return.status == "cancelled":
            return None, [], -1
        
        status_text, status_class = RETURN_STATUS_MAP.get(
            active_return.status, 
            (active_return.status, "bg-secondary")
        )
        
        # Parsuj items_json
        return_items = []
        if active_return.items_json:
            try:
                return_items = json.loads(active_return.items_json)
            except (json.JSONDecodeError, TypeError):
                pass

        never_shipped = order_package_never_shipped(self.db, order_id)
        can_mark_delivered = (
            active_return.status in {"pending", "in_transit"}
            and (
                not active_return.allegro_return_id
                or never_shipped
            )
        )
        order = self.db.query(Order).filter(Order.order_id == order_id).first()
        is_cod = bool(
            order
            and (
                order.payment_method_cod
                or "pobranie" in (order.payment_method or "").lower()
            )
        )
        skip_money_refund = is_cod and active_return.status == "not_collected"
        
        return_info = {
            "id": active_return.id,
            "status": active_return.status,
            "status_text": status_text,
            "status_class": status_class,
            "customer_name": active_return.customer_name,
            "return_items": return_items,
            "return_tracking_number": active_return.return_tracking_number,
            "return_carrier": active_return.return_carrier,
            "allegro_return_id": active_return.allegro_return_id,
            "messenger_notified": active_return.messenger_notified,
            "stock_restored": active_return.stock_restored,
            "refund_processed": active_return.refund_processed,
            "skip_money_refund": skip_money_refund,
            "notes": active_return.notes,
            "created_at": active_return.created_at,
            "updated_at": active_return.updated_at,
            "never_shipped": never_shipped,
            "can_mark_delivered": can_mark_delivered,
        }
        
        # Historia statusow zwrotu
        return_status_history = []
        return_logs = self.db.query(ReturnStatusLog).filter(
            ReturnStatusLog.return_id == active_return.id
        ).order_by(desc(ReturnStatusLog.timestamp)).all()
        
        for log in return_logs:
            log_status_text, log_status_class = RETURN_STATUS_MAP.get(
                log.status, (log.status, "bg-secondary")
            )
            return_status_history.append({
                "status": log.status,
                "status_text": log_status_text,
                "status_class": log_status_class,
                "timestamp": log.timestamp,
                "notes": log.notes,
            })
        
        # Indeks etapu zwrotu
        return_stage_keys = [s[0] for s in RETURN_STAGES]
        return_stage_index = -1
        if active_return.status in return_stage_keys:
            return_stage_index = return_stage_keys.index(active_return.status)
        elif active_return.status == "not_collected":
            return_stage_index = return_stage_keys.index("delivered")
        
        return return_info, return_status_history, return_stage_index
    
    def build_full_context(self, order: Order, return_id: Optional[int] = None) -> dict:
        """
        Buduj pelny kontekst dla widoku szczegolów zamówienia.
        
        Returns:
            dict ze wszystkimi danymi potrzebnymi do renderowania szablonu
        """
        # Produkty
        products = self.build_products_list(order)
        
        # Cena sprzedazy - dla pobrania (COD) uzywamy kwoty zamowienia zamiast payment_done
        is_cod = bool(order.payment_method_cod) or (
            order.payment_method and 'pobranie' in (order.payment_method or '').lower()
        )
        if is_cod:
            products_total = sum(
                Decimal(str(op.price_brutto or 0)) * op.quantity
                for op in order.products
            )
            delivery = Decimal(str(order.delivery_price or 0))
            sale_price = products_total + delivery
        else:
            sale_price = Decimal(str(order.payment_done)) if order.payment_done else Decimal("0")
        
        # Koszt pakowania
        try:
            packaging_cost = Decimal(str(settings_store.get("PACKAGING_COST") or "0.16"))
        except (ValueError, TypeError):
            packaging_cost = Decimal("0.16")
        
        # Dane billingowe
        billing = self.fetch_billing_data(order, sale_price)
        
        # Koszt zakupu
        purchase_cost, purchase_cost_is_actual = self.calculate_purchase_cost(order)
        
        # Suma oplat Allegro (pomniejszona o bonus z kampanii CB2)
        total_allegro_fees = (
            billing["commission"] + 
            billing["listing_fee"] + 
            billing["shipping_fee"] + 
            billing["promo_fee"] + 
            billing["other_fees"] -
            billing["campaign_bonus"]
        )
        
        # Zysk
        real_profit = sale_price - total_allegro_fees - purchase_cost - packaging_cost
        
        # Historia statusow
        status_history, current_status = self.build_status_history(order.order_id)
        current_stage_index = self.get_current_stage_index(current_status)
        
        # Informacje o zwrocie
        return_info, return_status_history, return_stage_index = self.build_return_info(order.order_id, return_id)

        from .order_cancel import can_cancel_order
        from .order_item_edit import can_edit_order_items

        status_key = current_status.get("status", "pobrano")

        return {
            "order": order,
            "products": products,
            "status_history": status_history,
            "current_status": current_status,
            "allegro_commission": billing["commission"],
            "promoted_commission": billing["promoted_commission"],
            "is_promoted_sale": billing["is_promoted_sale"],
            "promotion_type": billing["promotion_type"],
            "listing_fee": billing["listing_fee"],
            "allegro_shipping_fee": billing["shipping_fee"],
            "promo_fee": billing["promo_fee"],
            "other_fees": billing["other_fees"],
            "campaign_bonus": billing["campaign_bonus"],
            "total_allegro_fees": total_allegro_fees,
            "fee_platform": billing.get("fee_platform") or "allegro",
            "payment_fee_source": billing.get("payment_fee_source"),
            "shipping_source": billing.get("shipping_source"),
            "billing_data_available": billing["billing_data_available"],
            "billing_entries": billing["billing_entries"],
            "fee_details": billing["fee_details"],
            "purchase_cost": purchase_cost,
            "purchase_cost_is_actual": purchase_cost_is_actual,
            "packaging_cost": packaging_cost,
            "real_profit": real_profit,
            "shipping_stages": SHIPPING_STAGES,
            "current_stage_index": current_stage_index,
            "return_info": return_info,
            "order_returns": self._order_returns(order.order_id),
            "return_status_history": return_status_history,
            "return_stages": RETURN_STAGES,
            "return_stage_index": return_stage_index,
            "can_cancel_order": can_cancel_order(status_key),
            "can_edit_order_items": can_edit_order_items(status_key),
        }


def build_order_detail_context(db_session, order: Order, *, return_id=None) -> dict:
    """
    Wrapper funkcji dla kompatybilnosci.
    
    Usage:
        with get_session() as db:
            order = db.query(Order).filter(...).first()
            context = build_order_detail_context(db, order)
            return render_template("order_detail.html", **context)
    """
    builder = OrderDetailBuilder(db_session)
    return builder.build_full_context(order, return_id)
