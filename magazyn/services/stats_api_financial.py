"""Endpointy sprzedazowo-finansowe API statystyk."""

from __future__ import annotations

from dataclasses import dataclass

from .stats_endpoint import cached_stats
from ..allegro_api.billing import billing_period
from .stats_orders import order_matches, returned_orders_count
from .stats_endpoint_context import (
    AllegroOffer,
    Decimal,
    FinancialCalculator,
    OrderProduct,
    _bucket_key,
    _export_table,
    _fetch_orders,
    _is_cod,
    _json_error,
    _order_products_map,
    _order_revenue,
    _pct_change,
    _period_offsets,
    _to_ts,
    _upsert_billing_types,
    defaultdict,
    func,
    get_session,
    settings_store,
)


@cached_stats("overview", sources=["db.orders", "db.order_products", "db.returns"])
def stats_overview(filters):
    cs, ce, ps, pe = _period_offsets(filters)
    wow_end = ce
    wow_start = ce - 7 * 86400
    wow_prev_end = wow_start
    wow_prev_start = wow_start - 7 * 86400

    def _agg(start_ts: int, end_ts: int) -> dict:
        with get_session() as db:
            orders = _fetch_orders(db, filters, start_ts, end_ts)
            order_ids = [o.order_id for o in orders]
            products_map = _order_products_map(db, order_ids)

            revenue_gross = Decimal("0")
            items_sold = 0
            cod_orders = 0

            for order in orders:
                if _is_cod(order):
                    cod_orders += 1
                p = products_map.get(order.order_id, {"qty": 0, "gross": Decimal("0")})
                items_sold += int(p["qty"])
                revenue_gross += _order_revenue(order, products_map)

            orders_count = len(orders)
            aov = (revenue_gross / orders_count) if orders_count else Decimal("0")

            active_returns = returned_orders_count(db, order_ids)
            returns_rate = (Decimal(str(active_returns)) / Decimal(str(orders_count)) * 100) if orders_count else Decimal("0")
            cod_share = (Decimal(str(cod_orders)) / Decimal(str(orders_count)) * 100) if orders_count else Decimal("0")

        return {
            "revenue_gross": revenue_gross,
            "orders_count": Decimal(str(orders_count)),
            "items_sold": Decimal(str(items_sold)),
            "aov": aov,
            "returns_rate": returns_rate,
            "cod_share": cod_share,
        }

    cur = _agg(cs, ce)
    prv = _agg(ps, pe)
    wow_cur = _agg(wow_start, wow_end)
    wow_prv = _agg(wow_prev_start, wow_prev_end)

    def _kpi(key: str) -> dict:
        return {
            "value": float(cur[key]),
            "mom": _pct_change(cur[key], prv[key]),
            "wow": _pct_change(wow_cur[key], wow_prv[key]),
        }

    return {
        "kpi": {
            "revenue_gross": _kpi("revenue_gross"),
            "orders_count": _kpi("orders_count"),
            "items_sold": _kpi("items_sold"),
            "aov": _kpi("aov"),
            "returns_rate": _kpi("returns_rate"),
            "cod_share": _kpi("cod_share"),
        }
    }


@cached_stats("sales", sources=["db.orders", "db.order_products"])
def stats_sales(filters):
    current_start, current_end, prev_start, prev_end = _period_offsets(filters)

    with get_session() as db:
        current_orders = _fetch_orders(db, filters, current_start, current_end)
        prev_orders = _fetch_orders(db, filters, prev_start, prev_end)

        current_ids = [o.order_id for o in current_orders]
        prev_ids = [o.order_id for o in prev_orders]
        current_products = _order_products_map(db, current_ids)
        prev_products = _order_products_map(db, prev_ids)

        buckets: dict[str, dict[str, Decimal | int]] = defaultdict(
            lambda: {"revenue": Decimal("0"), "orders": 0, "items": 0}
        )

        for order in current_orders:
            key = _bucket_key(order.date_add or current_start, filters.granularity)
            buckets[key]["revenue"] = Decimal(str(buckets[key]["revenue"])) + _order_revenue(order, current_products)
            buckets[key]["orders"] = int(buckets[key]["orders"]) + 1
            buckets[key]["items"] = int(buckets[key]["items"]) + int(
                current_products.get(order.order_id, {}).get("qty", 0)
            )

        current_revenue = sum((_order_revenue(o, current_products) for o in current_orders), Decimal("0"))
        prev_revenue = sum((_order_revenue(o, prev_products) for o in prev_orders), Decimal("0"))

        cod_count = sum(1 for o in current_orders if _is_cod(o))
        online_count = len(current_orders) - cod_count
        total_count = len(current_orders) or 1

        allegro_count = sum(1 for o in current_orders if (o.platform or "") == "allegro")
        shop_count = sum(1 for o in current_orders if (o.platform or "") == "shop")
        ebay_count = sum(1 for o in current_orders if (o.platform or "") == "ebay")
        manual_count = len(current_orders) - allegro_count - shop_count - ebay_count

    series = [
        {
            "bucket": key,
            "revenue": float(value["revenue"]),
            "orders": int(value["orders"]),
            "items": int(value["items"]),
        }
        for key, value in sorted(buckets.items(), key=lambda x: x[0])
    ]

    return {
        "series": series,
        "split": {
            "payment": {
                "cod": round(cod_count / total_count * 100, 2),
                "online": round(online_count / total_count * 100, 2),
            },
            "platform": {
                "allegro": round(allegro_count / total_count * 100, 2),
                "shop": round(shop_count / total_count * 100, 2),
                "ebay": round(ebay_count / total_count * 100, 2),
                "manual": round(manual_count / total_count * 100, 2),
            },
        },
        "summary": {
            "revenue": float(current_revenue),
            "orders": len(current_orders),
            "mom": _pct_change(current_revenue, prev_revenue),
        },
    }


def _revenue(db, filters, start_ts: int, end_ts: int) -> Decimal:
    orders = _fetch_orders(db, filters, start_ts, end_ts)
    products_map = _order_products_map(db, [order.order_id for order in orders])
    return sum((_order_revenue(order, products_map) for order in orders), Decimal("0"))


@cached_stats("profit", sources=["db.orders", "db.order_products", "domain.financial"])
def stats_profit(filters):
    period = _period_offsets(filters)
    wow_end = period[1]
    wow_start = wow_end - 7 * 86400
    unfiltered = filters.platform == "all" and filters.payment_type == "all"

    with get_session() as db:
        revenue, prev_revenue, wow_revenue, wow_prev_revenue = (
            _revenue(db, filters, start, end)
            for start, end in (
                period[:2],
                period[2:],
                (wow_start, wow_end),
                (wow_start - 7 * 86400, wow_start),
            )
        )
        access_token = settings_store.get("ALLEGRO_ACCESS_TOKEN")
        # Koszty stale sa wspolne dla calej firmy, wiec nie obciazaja jednej platformy
        summary = FinancialCalculator(db, settings_store).get_period_summary(
            *period[:2],
            include_fixed_costs=unfiltered,
            access_token=access_token,
            order_filter=None if unfiltered else lambda order: order_matches(order, filters),
        )

    ads_cost = Decimal("0")
    if access_token and filters.platform in ("all", "allegro") and filters.payment_type == "all":
        from ..allegro_api import get_period_ads_cost

        ads = get_period_ads_cost(access_token, *billing_period(filters.date_from, filters.date_to))
        ads_cost = Decimal(str(ads["total_cost"]))
    net_profit = Decimal(str(summary.net_profit)) - ads_cost

    left = Decimal(str(summary.total_revenue))
    waterfall = [{"name": "Przychod", "value": float(left), "cumulative": float(left)}]
    for name, cost in (
        ("Koszty zakupu", summary.total_purchase_cost),
        ("Prowizje Allegro", summary.total_allegro_fees),
        ("Koszty pakowania", summary.total_packaging_cost),
        ("Koszty stale", summary.fixed_costs),
        ("Reklama", ads_cost),
    ):
        cost = Decimal(str(cost or 0))
        left -= cost
        waterfall.append({"name": name, "value": -float(cost), "cumulative": float(left)})
    waterfall.append(
        {"name": "Zysk netto", "value": float(net_profit), "cumulative": float(net_profit)}
    )

    return {
        "waterfall": waterfall,
        "summary": {
            "revenue": float(revenue),
            "net_profit": float(net_profit),
            "fixed_costs_included": unfiltered,
            "mom": _pct_change(revenue, prev_revenue),
            "wow": _pct_change(wow_revenue, wow_prev_revenue),
        },
    }


@cached_stats(
    "allegro-costs",
    sources=["allegro.billing", "allegro.ads", "db.orders", "db.order_products"],
)
def stats_allegro_costs(filters):
    access_token = settings_store.get("ALLEGRO_ACCESS_TOKEN")
    if not access_token:
        return _json_error(
            "ALLEGRO_TOKEN_MISSING",
            "Brak tokenu Allegro - nie mozna pobrac kosztow Allegro",
            400,
        )

    from ..allegro_api import fetch_all_billing_entries, fetch_billing_types, get_period_ads_cost

    since, until = billing_period(filters.date_from, filters.date_to)
    entries = fetch_all_billing_entries(
        access_token, occurred_at_gte=since, occurred_at_lte=until
    )

    types_data = fetch_billing_types(access_token)
    if isinstance(types_data, dict):
        types_list = types_data.get("billingTypes", [])
    else:
        types_list = types_data or []
    api_type_name_map = {
        t.get("id"): t.get("description") or t.get("name") or t.get("id")
        for t in types_list
        if t.get("id")
    }

    agg: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for e in entries:
        t = (e.get("type") or {}).get("id") or "UNKNOWN"
        amount = Decimal(str((e.get("value") or {}).get("amount") or 0))
        if amount < 0:
            agg[t] += abs(amount)

    ads_result = get_period_ads_cost(access_token, since, until)
    ads_total = Decimal(str(ads_result.get("total_cost") or 0))

    with get_session() as db:
        db_type_name_map = _upsert_billing_types(db, types_list)
        type_name_map = {**db_type_name_map, **api_type_name_map}
        orders = _fetch_orders(db, filters, _to_ts(filters.date_from), _to_ts(filters.date_to))
        order_ids = [o.order_id for o in orders]
        products_map = _order_products_map(db, order_ids)
        revenue = sum((_order_revenue(o, products_map) for o in orders), Decimal("0"))

    allegro_total = sum(agg.values(), Decimal("0"))
    allegro_pct = (allegro_total / revenue * 100) if revenue > 0 else Decimal("0")
    ads_pct = (ads_total / revenue * 100) if revenue > 0 else Decimal("0")

    return {
        "fees_by_type": [
            {
                "type": k,
                "name": type_name_map.get(k, k),
                "amount": float(v),
            }
            for k, v in sorted(agg.items(), key=lambda x: str(x[0]))
        ],
        "daily_ads": ads_result.get("daily_costs", []),
        "totals": {
            "allegro_total": float(allegro_total),
            "ads_total": float(ads_total),
            "allegro_pct_revenue": float(allegro_pct),
            "ads_pct_revenue": float(ads_pct),
        },
    }


_ADS_FEES = {"NSP", "ADS", "FEA", "DPG", "PRO"}
_PROMOTED_COMMISSIONS = {"BRG", "FSF"}
_CAMPAIGN_BONUSES = {"CB2"}


@dataclass
class _AdsCost:
    """Koszt reklam jednej oferty albo kampanii."""

    name: str
    ads_fee: Decimal = Decimal("0")
    promoted_commission: Decimal = Decimal("0")
    campaign_bonus: Decimal = Decimal("0")

    def add(self, type_id: str, amount: Decimal) -> None:
        if type_id in _ADS_FEES and amount < 0:
            self.ads_fee -= amount
        elif type_id in _PROMOTED_COMMISSIONS and amount < 0:
            self.promoted_commission -= amount
        elif type_id in _CAMPAIGN_BONUSES and amount > 0:
            self.campaign_bonus += amount

    @property
    def net(self) -> Decimal:
        return self.ads_fee + self.promoted_commission - self.campaign_bonus

    def as_dict(self) -> dict:
        return {
            "ads_fee": float(self.ads_fee),
            "promoted_commission": float(self.promoted_commission),
            "campaign_bonus": float(self.campaign_bonus),
            "net_ads_spend": float(self.net),
        }


def _entry_campaign(entry: dict) -> tuple[str, str]:
    campaign = entry.get("campaign") or {}
    campaign_id = campaign.get("id") or entry.get("campaignId") or entry.get("campaign_id") or ""
    campaign_id = str(campaign_id).strip()
    name = campaign.get("name") or entry.get("campaignName") or entry.get("campaign_name")
    return campaign_id, str(name or campaign_id or "-")


def _collect_ads_costs(entries) -> tuple[dict[str, _AdsCost], dict[str, _AdsCost], Decimal]:
    """Koszty wedlug oferty, wedlug kampanii oraz oplaty reklamowe bez oferty."""
    offers: dict[str, _AdsCost] = {}
    campaigns: dict[str, _AdsCost] = {}
    account = _AdsCost("")
    for entry in entries:
        type_id = (entry.get("type") or {}).get("id") or "UNKNOWN"
        if type_id not in _ADS_FEES | _PROMOTED_COMMISSIONS | _CAMPAIGN_BONUSES:
            continue
        amount = Decimal(str((entry.get("value") or {}).get("amount") or 0))
        offer = entry.get("offer") or {}
        offer_id = str(offer.get("id") or "").strip()
        campaign_id, campaign_name = _entry_campaign(entry)
        if offer_id:
            name = str(offer.get("name") or "-")
            offers.setdefault(offer_id, _AdsCost(name)).add(type_id, amount)
        else:
            account.add(type_id, amount)
        if campaign_id:
            campaigns.setdefault(campaign_id, _AdsCost(campaign_name)).add(type_id, amount)
    return offers, campaigns, account.ads_fee


def _sales_by_offer(db, order_ids: list[str]) -> dict[str, tuple[int, int, Decimal]]:
    """Zamowienia, sztuki i przychod wedlug oferty."""
    if not order_ids:
        return {}
    rows = (
        db.query(
            OrderProduct.auction_id,
            func.count(func.distinct(OrderProduct.order_id)),
            func.sum(OrderProduct.quantity),
            func.sum(OrderProduct.price_brutto * OrderProduct.quantity),
        )
        .filter(OrderProduct.order_id.in_(order_ids), OrderProduct.auction_id.isnot(None))
        .group_by(OrderProduct.auction_id)
    )
    return {
        str(offer_id): (int(orders or 0), int(items or 0), Decimal(str(revenue or 0)))
        for offer_id, orders, items, revenue in rows
    }


def _roas(revenue: Decimal, spend: Decimal) -> float | None:
    return round(float(revenue / spend), 2) if spend > 0 else None


def _ads_offer_row(offer_id: str, cost: _AdsCost, offer, sales: tuple[int, int, Decimal]) -> dict:
    orders, items, revenue = sales
    return {
        "offer_id": offer_id,
        "offer_name": cost.name,
        "publication_status": offer.publication_status if offer else "UNKNOWN",
        "current_price": float(offer.price) if offer and offer.price is not None else None,
        **cost.as_dict(),
        "orders_count": orders,
        "items_sold": items,
        "revenue": float(revenue),
        "roas": _roas(revenue, cost.net),
    }


@cached_stats(
    "ads-offer-analytics",
    sources=["allegro.billing", "db.allegro_offers", "db.order_products", "db.orders"],
    export=True,
)
def stats_ads_offer_analytics(filters, *, export_format):
    """Koszty reklam ofert i kampanii z billingu, zestawione ze sprzedaza."""
    access_token = settings_store.get("ALLEGRO_ACCESS_TOKEN")
    if not access_token:
        return _json_error(
            "ALLEGRO_TOKEN_MISSING",
            "Brak tokenu Allegro - nie mozna pobrac analityki reklam i ofert",
            400,
        )

    from ..allegro_api import fetch_all_billing_entries

    since, until = billing_period(filters.date_from, filters.date_to)
    entries = fetch_all_billing_entries(
        access_token, occurred_at_gte=since, occurred_at_lte=until
    )
    offer_costs, campaign_costs, account_ads = _collect_ads_costs(entries)

    with get_session() as db:
        offers = {
            offer.offer_id: offer
            for offer in db.query(AllegroOffer).filter(AllegroOffer.offer_id.in_(offer_costs))
        }
        active_offers = (
            db.query(AllegroOffer).filter(AllegroOffer.publication_status == "ACTIVE").count()
        )
        orders = _fetch_orders(db, filters, _to_ts(filters.date_from), _to_ts(filters.date_to))
        all_sales = _sales_by_offer(db, [order.order_id for order in orders])

    sales = {offer_id: all_sales.get(offer_id, (0, 0, Decimal("0"))) for offer_id in offer_costs}
    top_offers = sorted(
        (
            _ads_offer_row(offer_id, cost, offers.get(offer_id), sales[offer_id])
            for offer_id, cost in offer_costs.items()
        ),
        key=lambda row: (row["net_ads_spend"], row["ads_fee"]),
        reverse=True,
    )
    if export_format:
        return _export_table(top_offers, "ads_offer_analytics", export_format)

    top_campaigns = sorted(
        (
            {"campaign_id": campaign_id, "campaign_name": cost.name, **cost.as_dict()}
            for campaign_id, cost in campaign_costs.items()
        ),
        key=lambda row: row["net_ads_spend"],
        reverse=True,
    )
    total = _AdsCost(
        "",
        sum((cost.ads_fee for cost in offer_costs.values()), Decimal("0")),
        sum((cost.promoted_commission for cost in offer_costs.values()), Decimal("0")),
        sum((cost.campaign_bonus for cost in offer_costs.values()), Decimal("0")),
    )
    revenue = sum((row[2] for row in sales.values()), Decimal("0"))

    return {
        "summary": {
            "account_level_ads_total": float(account_ads),
            "offer_ads_total": float(total.ads_fee),
            "promoted_commission_total": float(total.promoted_commission),
            "campaign_bonus_total": float(total.campaign_bonus),
            "net_ads_spend_total": float(total.net + account_ads),
            "offers_with_ads_cost": len(offer_costs),
            "active_offers_total": active_offers,
            "offers_with_sales": sum(1 for row in sales.values() if row[0] > 0),
            "offer_attributed_revenue": float(revenue),
            "roas_offer_level": _roas(revenue, total.net),
            "campaigns_detected": len(campaign_costs),
        },
        "top_offers": top_offers[:12],
        "top_campaigns": top_campaigns[:12],
        "availability": {
            "offer_level_ads_cost": True,
            "campaign_level_ads_cost": bool(campaign_costs),
            "offer_level_views_ctr": False,
            "offer_level_conversion": False,
            "note": "Dostepne: koszty reklam i prowizje promowane z billing entries + dane ofert/sprzedazy z DB. Brak natywnego feedu views/CTR/conversion w obecnej integracji.",
        },
    }
