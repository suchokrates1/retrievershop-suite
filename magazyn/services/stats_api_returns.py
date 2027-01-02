"""Endpointy zwrotow API statystyk."""

from __future__ import annotations

from .stats_endpoint import cached_stats
from .stats_orders import returned_orders_count
from .stats_endpoint_context import (
    Decimal,
    Order,
    Return,
    ReturnStatusLog,
    _build_alerts,
    _fetch_orders,
    _is_cod,
    _to_ts,
    defaultdict,
    get_session,
)


@cached_stats("refund-timeline", sources=["db.returns", "db.return_status_logs", "db.orders"])
def stats_refund_timeline(filters):
    """KPI czasu przejsc zwrotu od zgloszenia do refundu."""
    start_dt = filters.date_from
    end_dt = filters.date_to

    with get_session() as db:
        returns_query = db.query(Return).filter(Return.created_at >= start_dt, Return.created_at < end_dt)
        if filters.platform != "all":
            returns_query = returns_query.join(Order, Return.order_id == Order.order_id).filter(Order.platform == filters.platform)
        returns_data = returns_query.all()

        if filters.payment_type != "all":
            order_ids = [ret.order_id for ret in returns_data if ret.order_id]
            orders_map = {}
            if order_ids:
                orders_map = {o.order_id: o for o in db.query(Order).filter(Order.order_id.in_(order_ids)).all()}
            filtered_returns = []
            for ret in returns_data:
                order = orders_map.get(ret.order_id)
                if not order:
                    continue
                if filters.payment_type == "cod" and _is_cod(order):
                    filtered_returns.append(ret)
                if filters.payment_type == "online" and not _is_cod(order):
                    filtered_returns.append(ret)
            returns_data = filtered_returns

        return_ids = [ret.id for ret in returns_data]
        logs_by_return: dict[int, list[ReturnStatusLog]] = defaultdict(list)
        if return_ids:
            logs = (
                db.query(ReturnStatusLog)
                .filter(ReturnStatusLog.return_id.in_(return_ids))
                .order_by(ReturnStatusLog.return_id.asc(), ReturnStatusLog.timestamp.asc())
                .all()
            )
            for log in logs:
                logs_by_return[log.return_id].append(log)

    request_to_delivered: list[float] = []
    delivered_to_refund: list[float] = []
    request_to_refund: list[float] = []
    delivered_count = 0
    refunded_count = 0

    for ret in returns_data:
        delivered_at = None
        refunded_at = None
        for log in logs_by_return.get(ret.id, []):
            status = (log.status or "").strip().lower()
            if status == "delivered" and delivered_at is None:
                delivered_at = log.timestamp
            if status == "completed" and refunded_at is None:
                refunded_at = log.timestamp

        if delivered_at and ret.created_at and delivered_at >= ret.created_at:
            delivered_count += 1
            request_to_delivered.append((delivered_at - ret.created_at).total_seconds() / 3600)

        if refunded_at and ret.created_at and refunded_at >= ret.created_at:
            refunded_count += 1
            request_to_refund.append((refunded_at - ret.created_at).total_seconds() / 3600)

        if delivered_at and refunded_at and refunded_at >= delivered_at:
            delivered_to_refund.append((refunded_at - delivered_at).total_seconds() / 3600)

    def _metric(values: list[float]) -> dict[str, float | int]:
        if not values:
            return {"count": 0, "avg_hours": 0.0, "median_hours": 0.0, "p95_hours": 0.0}
        sorted_values = sorted(values)
        return {
            "count": len(sorted_values),
            "avg_hours": round(sum(sorted_values) / len(sorted_values), 2),
            "median_hours": round(sorted_values[len(sorted_values) // 2], 2),
            "p95_hours": round(sorted_values[int(0.95 * (len(sorted_values) - 1))], 2),
        }

    return {
        "summary": {
            "returns_total": len(returns_data),
            "delivered_count": delivered_count,
            "refunded_count": refunded_count,
        },
        "transitions": {
            "request_to_delivered": _metric(request_to_delivered),
            "delivered_to_refund": _metric(delivered_to_refund),
            "request_to_refund": _metric(request_to_refund),
        },
    }


@cached_stats("returns", sources=["db.returns", "db.orders"])
def stats_returns(filters):
    start_ts = _to_ts(filters.date_from)
    end_ts = _to_ts(filters.date_to)

    with get_session() as db:
        orders = _fetch_orders(db, filters, start_ts, end_ts)
        order_ids = {o.order_id for o in orders}

        # Zwrot nalezy do okresu zakupu, wiec odsetek liczy te same zamowienia.
        returns_data = (
            db.query(Return).filter(Return.order_id.in_(order_ids)).all()
            if order_ids
            else []
        )

        status_counts = {
            "pending": 0,
            "in_transit": 0,
            "delivered": 0,
            "completed": 0,
            "cancelled": 0,
        }
        for ret in returns_data:
            status_counts[ret.status] = status_counts.get(ret.status, 0) + 1

        total_returns = len(returns_data)
        refund_processed = sum(1 for ret in returns_data if bool(ret.refund_processed))
        stock_restored = sum(1 for ret in returns_data if bool(ret.stock_restored))

        returned_orders = returned_orders_count(db, order_ids)
        returns_rate = (Decimal(returned_orders) / Decimal(len(order_ids)) * 100) if order_ids else Decimal("0")
        refund_success_rate = (Decimal(str(refund_processed)) / Decimal(str(total_returns)) * 100) if total_returns else Decimal("0")
        stock_restore_rate = (Decimal(str(stock_restored)) / Decimal(str(total_returns)) * 100) if total_returns else Decimal("0")

    alerts = _build_alerts(
        returns_rate=float(returns_rate),
        refund_rate=float(refund_success_rate),
    )

    return {
        "summary": {
            "returns_total": total_returns,
            "returns_rate": float(returns_rate),
            "refund_processed": refund_processed,
            "refund_success_rate": float(refund_success_rate),
            "stock_restored": stock_restored,
            "stock_restore_rate": float(stock_restore_rate),
        },
        "status_breakdown": status_counts,
        "alerts": alerts,
    }
