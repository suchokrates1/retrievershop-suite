"""Orkiestracja pojedynczego cyklu synchronizacji zamowien."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class OrderSyncCallbacks:
    sync_from_allegro_events: Callable[[Any], dict]
    refresh_order_profit_cache: Callable[[Any], dict]
    sync_allegro_fulfillment: Callable[[Any], dict]
    process_pending_invoices: Callable[[], dict]
    cancel_stale_unpaid_orders: Callable[[], dict]
    get_last_offer_sync_date: Callable[[], Optional[str]]
    set_last_offer_sync_date: Callable[[str], None]


class OrderSyncCycle:
    def __init__(self, *, logger: logging.Logger, callbacks: OrderSyncCallbacks):
        self.logger = logger
        self.callbacks = callbacks

    def run(self, app: Any) -> None:
        with app.app_context():
            for step in (
                self.run_data_integrity_canary,
                partial(self.run_allegro_events_sync, app),
                self.run_woo_orders_sync,
                self.run_parcel_tracking_sync,
                partial(self.run_profit_cache_refresh, app),
                partial(self.run_allegro_fulfillment_sync, app),
                self.run_returns_sync,
                self.run_invoice_processing,
                self.run_notification_retry,
                self.run_unpaid_auto_cancel,
                self.run_allegro_ratings_snapshot,
                self.run_daily_offer_and_promo_sync,
            ):
                # Blad jednego kroku nie zatrzymuje faktur ani zwrotow.
                try:
                    step()
                except Exception as exc:
                    self.logger.error("Blad kroku synchronizacji: %s", exc, exc_info=True)

    def run_data_integrity_canary(self) -> None:
        """Wykryj nagly, nienaturalny spadek liczby rekordow w bazie (patrz
        services/data_integrity_canary.py) i wyslij alert jesli tak sie stalo.
        Zabezpieczenie po incydencie z 2026-07-01 (DROP ALL na produkcji)."""
        from .data_integrity_canary import check_data_integrity

        try:
            stats = check_data_integrity()
            if stats["alerts"]:
                self.logger.critical(
                    "Data integrity canary: WYKRYTO ANOMALIE - %s", stats["alerts"]
                )
        except Exception as exc:
            self.logger.error(
                "Error in data integrity canary: %s", exc, exc_info=True
            )

    def run_allegro_events_sync(self, app: Any) -> None:
        self.logger.info("Starting Allegro Events sync")
        ev_stats = self.callbacks.sync_from_allegro_events(app)
        self.logger.info(
            f"Allegro Events sync completed: events={ev_stats['events_fetched']}, "
            f"synced={ev_stats['orders_synced']}, cancelled={ev_stats['orders_cancelled']}, "
            f"errors={ev_stats['errors']}"
        )

    def run_woo_orders_sync(self) -> None:
        from .woo_order_sync import sync_woo_orders

        self.logger.info("Starting WooCommerce orders sync")
        try:
            stats = sync_woo_orders()
            self.logger.info("WooCommerce orders sync completed: %s", stats)
        except Exception as exc:
            self.logger.error("WooCommerce orders sync failed: %s", exc, exc_info=True)

    def run_parcel_tracking_sync(self) -> None:
        from ..parcel_tracking import sync_parcel_statuses

        self.logger.info("Starting automatic parcel tracking sync")
        stats = sync_parcel_statuses()
        self.logger.info(
            f"Parcel tracking sync completed: checked={stats['checked']}, "
            f"updated={stats['updated']}, errors={stats['errors']}"
        )

    def run_profit_cache_refresh(self, app: Any) -> None:
        self.logger.info("Starting real profit cache refresh")
        profit_stats = self.callbacks.refresh_order_profit_cache(app)
        self.logger.info(
            f"Real profit cache refresh completed: checked={profit_stats['checked']}, "
            f"updated={profit_stats['updated']}, finalized={profit_stats['finalized']}, "
            f"pending={profit_stats['pending']}, errors={profit_stats['errors']}"
        )

    def run_allegro_fulfillment_sync(self, app: Any) -> None:
        self.logger.info("Starting Allegro fulfillment sync")
        f_stats = self.callbacks.sync_allegro_fulfillment(app)
        self.logger.info(
            f"Allegro fulfillment sync completed: checked={f_stats['checked']}, "
            f"updated={f_stats['updated']}, errors={f_stats['errors']}"
        )

    def run_returns_sync(self) -> None:
        from .return_sync import sync_returns

        self.logger.info("Starting automatic returns sync")
        returns_stats = sync_returns()
        self.logger.info(f"Returns sync completed: {returns_stats}")

    def run_invoice_processing(self) -> None:
        try:
            inv_stats = self.callbacks.process_pending_invoices()
            if inv_stats["processed"] > 0:
                self.logger.info(
                    f"Invoice processing: processed={inv_stats['processed']}, "
                    f"success={inv_stats['success']}, errors={inv_stats['errors']}"
                )
        except Exception as inv_err:
            self.logger.error(f"Error in invoice processing: {inv_err}", exc_info=True)

    def run_notification_retry(self) -> None:
        try:
            from .notification_retry import retry_pending_allegro_notifications

            stats = retry_pending_allegro_notifications()
            if stats["retried"] > 0:
                self.logger.info(
                    "Notification retry: checked=%s retried=%s success=%s errors=%s",
                    stats["checked"],
                    stats["retried"],
                    stats["success"],
                    stats["errors"],
                )
        except Exception as exc:
            self.logger.error("Error in notification retry: %s", exc, exc_info=True)

    def run_allegro_ratings_snapshot(self) -> None:
        try:
            from .allegro_ratings_snapshot import sync_ratings_snapshot

            snap = sync_ratings_snapshot(force=False)
            self.logger.debug(
                "Allegro ratings snapshot ok: %s%% / %s",
                snap.get("recommended_percentage"),
                snap.get("ratings_received_total"),
            )
        except Exception as exc:
            self.logger.warning("Allegro ratings snapshot failed: %s", exc)

    def run_unpaid_auto_cancel(self) -> None:
        try:
            cancel_stats = self.callbacks.cancel_stale_unpaid_orders()
            if cancel_stats["cancelled"] > 0:
                self.logger.info(
                    f"Unpaid auto-cancel: checked={cancel_stats['checked']}, "
                    f"cancelled={cancel_stats['cancelled']}, errors={cancel_stats['errors']}"
                )
        except Exception as cancel_err:
            self.logger.error(f"Error in unpaid auto-cancel: {cancel_err}", exc_info=True)

    def run_daily_allegro_offer_sync(self) -> None:
        from ..allegro_sync import sync_offers
        from .allegro_offer_content import sync_linked_offers_content

        self.logger.info("Starting daily Allegro offer sync")
        offer_stats = sync_offers()
        self.logger.info(f"Daily offer sync completed: {offer_stats}")
        try:
            content_stats = sync_linked_offers_content(limit=80)
            self.logger.info("Allegro offer content sync: %s", content_stats)
        except Exception as exc:
            self.logger.error("Allegro content sync failed: %s", exc, exc_info=True)

    def run_daily_woo_catalog_sync(self) -> None:
        from .woo_catalog_sync import sync_catalog_to_woo
        from .woo_stock_reconcile import reconcile_woo_stock

        # Niedziela = pelny przebieg (odswiezenie snapshotow); w tygodniu tylko delty.
        mode = "full" if datetime.now().weekday() == 6 else "incremental"
        self.logger.info("Starting daily Woo catalog sync mode=%s", mode)
        try:
            woo_stats = sync_catalog_to_woo(
                limit=300,
                refresh_content=False,
                mode=mode,
            )
            self.logger.info("Woo catalog sync: %s", woo_stats)
        except Exception as exc:
            self.logger.error("Woo catalog sync failed: %s", exc, exc_info=True)
        try:
            recon = reconcile_woo_stock(dry_run=False)
            self.logger.info("Woo stock reconcile: %s", recon)
        except Exception as exc:
            self.logger.error("Woo stock reconcile failed: %s", exc, exc_info=True)

    def run_daily_promo_sync(self) -> None:
        from .allegro_promotions import get_promotions_summary

        self.logger.info("Starting daily promo sync")
        promo_summary = get_promotions_summary()
        if promo_summary.error:
            self.logger.warning(f"Promo sync warning: {promo_summary.error}")
        else:
            self.logger.info(
                f"Promo sync completed: active={promo_summary.active_count}, "
                f"renewing_tomorrow={len(promo_summary.renewing_tomorrow)}"
            )

    def run_daily_offer_and_promo_sync(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        if self.callbacks.get_last_offer_sync_date() == today:
            self.logger.debug("Offer sync already done today, skipping")
            return

        try:
            self.run_daily_allegro_offer_sync()
            self.run_daily_woo_catalog_sync()
            self.callbacks.set_last_offer_sync_date(today)
        except Exception as offer_err:
            self.logger.error(f"Error in daily offer sync: {offer_err}", exc_info=True)

        try:
            self.run_daily_promo_sync()
        except Exception as promo_err:
            self.logger.error(f"Error in promo sync: {promo_err}", exc_info=True)


__all__ = ["OrderSyncCallbacks", "OrderSyncCycle"]