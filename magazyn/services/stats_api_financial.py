"""Endpointy sprzedazowo-finansowe API statystyk."""

from __future__ import annotations

from .stats_endpoint import cached_stats
from ..allegro_api.billing import billing_period
from .stats_orders import order_matches, returned_orders_count
from .stats_endpoint_context import (
    AllegroOffer,
    Decimal,
    FinancialCalculator,
    OrderProduct,
    Return,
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
    logger,
    settings_store,
    time,
    timedelta,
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


@cached_stats(
    "ads-offer-analytics",
    sources=["allegro.billing", "db.allegro_offers", "db.order_products", "db.orders"],
    export=True,
)
def stats_ads_offer_analytics(filters, *, export_format):
    """Priorytet C: rozszerzone dane reklam i offer analytics na bazie dostepnych danych."""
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

    ads_types = {"NSP", "ADS", "FEA", "DPG", "PRO"}
    promoted_commission_types = {"BRG", "FSF"}
    bonus_types = {"CB2"}

    offer_costs: dict[str, dict[str, Decimal | str]] = {}
    campaign_costs: dict[str, dict[str, Decimal | str]] = {}
    account_level_ads_total = Decimal("0")

    for entry in entries:
        type_id = (entry.get("type") or {}).get("id") or "UNKNOWN"
        amount = Decimal(str((entry.get("value") or {}).get("amount") or 0))
        offer_info = entry.get("offer") or {}
        offer_id = str(offer_info.get("id") or "").strip()
        offer_name = offer_info.get("name") or "-"

        campaign_info = entry.get("campaign") or {}
        campaign_id = str(
            campaign_info.get("id")
            or entry.get("campaignId")
            or entry.get("campaign_id")
            or ""
        ).strip()
        campaign_name = (
            campaign_info.get("name")
            or entry.get("campaignName")
            or entry.get("campaign_name")
            or campaign_id
            or "-"
        )

        if type_id not in (ads_types | promoted_commission_types | bonus_types):
            continue

        if not offer_id:
            if type_id in ads_types and amount < 0:
                account_level_ads_total += abs(amount)
            # Wpisy kampanii bez offer_id nadal moga byc przydatne do agregacji kampanijnej.
            if campaign_id:
                campaign_row = campaign_costs.setdefault(
                    campaign_id,
                    {
                        "campaign_id": campaign_id,
                        "campaign_name": str(campaign_name),
                        "ads_fee": Decimal("0"),
                        "promoted_commission": Decimal("0"),
                        "campaign_bonus": Decimal("0"),
                    },
                )
                if type_id in ads_types and amount < 0:
                    campaign_row["ads_fee"] = Decimal(str(campaign_row["ads_fee"])) + abs(amount)
                elif type_id in promoted_commission_types and amount < 0:
                    campaign_row["promoted_commission"] = Decimal(str(campaign_row["promoted_commission"])) + abs(amount)
                elif type_id in bonus_types and amount > 0:
                    campaign_row["campaign_bonus"] = Decimal(str(campaign_row["campaign_bonus"])) + amount
            continue

        row = offer_costs.setdefault(
            offer_id,
            {
                "offer_id": offer_id,
                "offer_name": str(offer_name),
                "ads_fee": Decimal("0"),
                "promoted_commission": Decimal("0"),
                "campaign_bonus": Decimal("0"),
            },
        )

        if type_id in ads_types and amount < 0:
            row["ads_fee"] = Decimal(str(row["ads_fee"])) + abs(amount)
        elif type_id in promoted_commission_types and amount < 0:
            row["promoted_commission"] = Decimal(str(row["promoted_commission"])) + abs(amount)
        elif type_id in bonus_types and amount > 0:
            row["campaign_bonus"] = Decimal(str(row["campaign_bonus"])) + amount

        if campaign_id:
            campaign_row = campaign_costs.setdefault(
                campaign_id,
                {
                    "campaign_id": campaign_id,
                    "campaign_name": str(campaign_name),
                    "ads_fee": Decimal("0"),
                    "promoted_commission": Decimal("0"),
                    "campaign_bonus": Decimal("0"),
                },
            )
            if type_id in ads_types and amount < 0:
                campaign_row["ads_fee"] = Decimal(str(campaign_row["ads_fee"])) + abs(amount)
            elif type_id in promoted_commission_types and amount < 0:
                campaign_row["promoted_commission"] = Decimal(str(campaign_row["promoted_commission"])) + abs(amount)
            elif type_id in bonus_types and amount > 0:
                campaign_row["campaign_bonus"] = Decimal(str(campaign_row["campaign_bonus"])) + amount

    start_ts = _to_ts(filters.date_from)
    end_ts = _to_ts(filters.date_to)
    with get_session() as db:
        offers_map = {
            o.offer_id: o
            for o in db.query(AllegroOffer).filter(AllegroOffer.offer_id.in_(list(offer_costs.keys()))).all()
        }
        active_offers_total = db.query(AllegroOffer).filter(AllegroOffer.publication_status == "ACTIVE").count()

        orders = _fetch_orders(db, filters, start_ts, end_ts)
        order_ids = [o.order_id for o in orders]

        sales_by_offer: dict[str, dict[str, Decimal | int]] = defaultdict(lambda: {"orders": 0, "items": 0, "revenue": Decimal("0")})
        if order_ids:
            sales_rows = (
                db.query(
                    OrderProduct.auction_id,
                    func.count(func.distinct(OrderProduct.order_id)).label("orders"),
                    func.sum(OrderProduct.quantity).label("items"),
                    func.sum(OrderProduct.price_brutto * OrderProduct.quantity).label("revenue"),
                )
                .filter(
                    OrderProduct.order_id.in_(order_ids),
                    OrderProduct.auction_id.isnot(None),
                )
                .group_by(OrderProduct.auction_id)
                .all()
            )
            for row in sales_rows:
                oid = str(row.auction_id)
                sales_by_offer[oid] = {
                    "orders": int(row.orders or 0),
                    "items": int(row.items or 0),
                    "revenue": Decimal(str(row.revenue or 0)),
                }

    top_rows: list[dict] = []
    total_offer_ads_fee = Decimal("0")
    total_promoted_commission = Decimal("0")
    total_campaign_bonus = Decimal("0")
    offers_with_sales = 0
    total_offer_revenue = Decimal("0")

    for offer_id, row in offer_costs.items():
        ads_fee = Decimal(str(row["ads_fee"]))
        promoted_commission = Decimal(str(row["promoted_commission"]))
        campaign_bonus = Decimal(str(row["campaign_bonus"]))
        net_ads_spend = ads_fee + promoted_commission - campaign_bonus

        total_offer_ads_fee += ads_fee
        total_promoted_commission += promoted_commission
        total_campaign_bonus += campaign_bonus

        offer_db = offers_map.get(offer_id)
        sales = sales_by_offer.get(offer_id, {"orders": 0, "items": 0, "revenue": Decimal("0")})
        if int(sales["orders"]) > 0:
            offers_with_sales += 1
        total_offer_revenue += Decimal(str(sales["revenue"]))

        roas = None
        if net_ads_spend > 0:
            roas = round(float(Decimal(str(sales["revenue"])) / net_ads_spend), 2)

        top_rows.append(
            {
                "offer_id": offer_id,
                "offer_name": row["offer_name"],
                "publication_status": offer_db.publication_status if offer_db else "UNKNOWN",
                "current_price": float(Decimal(str(offer_db.price))) if offer_db and offer_db.price is not None else None,
                "ads_fee": float(ads_fee),
                "promoted_commission": float(promoted_commission),
                "campaign_bonus": float(campaign_bonus),
                "net_ads_spend": float(net_ads_spend),
                "orders_count": int(sales["orders"]),
                "items_sold": int(sales["items"]),
                "revenue": float(Decimal(str(sales["revenue"]))),
                "roas": roas,
            }
        )

    top_rows.sort(key=lambda r: (r["net_ads_spend"], r["ads_fee"]), reverse=True)

    top_campaigns: list[dict] = []
    for row in campaign_costs.values():
        ads_fee = Decimal(str(row["ads_fee"]))
        promoted_commission = Decimal(str(row["promoted_commission"]))
        campaign_bonus = Decimal(str(row["campaign_bonus"]))
        net_ads_spend = ads_fee + promoted_commission - campaign_bonus
        top_campaigns.append(
            {
                "campaign_id": str(row["campaign_id"]),
                "campaign_name": str(row["campaign_name"]),
                "ads_fee": float(ads_fee),
                "promoted_commission": float(promoted_commission),
                "campaign_bonus": float(campaign_bonus),
                "net_ads_spend": float(net_ads_spend),
            }
        )
    top_campaigns.sort(key=lambda item: item["net_ads_spend"], reverse=True)

    net_offer_ads_spend = total_offer_ads_fee + total_promoted_commission - total_campaign_bonus
    roas_offer_level = None
    if net_offer_ads_spend > 0:
        roas_offer_level = round(float(total_offer_revenue / net_offer_ads_spend), 2)

    if export_format:
        export_rows = [
            {
                "offer_id": row["offer_id"],
                "offer_name": row["offer_name"],
                "publication_status": row["publication_status"],
                "current_price": row["current_price"],
                "ads_fee": row["ads_fee"],
                "promoted_commission": row["promoted_commission"],
                "campaign_bonus": row["campaign_bonus"],
                "net_ads_spend": row["net_ads_spend"],
                "orders_count": row["orders_count"],
                "items_sold": row["items_sold"],
                "revenue": row["revenue"],
                "roas": row["roas"],
            }
            for row in top_rows
        ]
        return _export_table(export_rows, "ads_offer_analytics", export_format)

    return {
        "summary": {
            "account_level_ads_total": float(account_level_ads_total),
            "offer_ads_total": float(total_offer_ads_fee),
            "promoted_commission_total": float(total_promoted_commission),
            "campaign_bonus_total": float(total_campaign_bonus),
            "net_ads_spend_total": float(total_offer_ads_fee + total_promoted_commission - total_campaign_bonus + account_level_ads_total),
            "offers_with_ads_cost": len(offer_costs),
            "active_offers_total": active_offers_total,
            "offers_with_sales": offers_with_sales,
            "offer_attributed_revenue": float(total_offer_revenue),
            "roas_offer_level": roas_offer_level,
            "campaigns_detected": len(campaign_costs),
        },
        "top_offers": top_rows[:12],
        "top_campaigns": top_campaigns[:12],
        "availability": {
            "offer_level_ads_cost": True,
            "campaign_level_ads_cost": len(campaign_costs) > 0,
            "offer_level_views_ctr": False,
            "offer_level_conversion": False,
            "note": "Dostepne: koszty reklam i prowizje promowane z billing entries + dane ofert/sprzedazy z DB. Brak natywnego feedu views/CTR/conversion w obecnej integracji.",
        },
    }
