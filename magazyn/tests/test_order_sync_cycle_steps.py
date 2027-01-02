"""Cykl synchronizacji: blad jednego kroku nie zatrzymuje nastepnych."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

from magazyn.services.order_sync_cycle import OrderSyncCycle

STEPS = [
    "run_data_integrity_canary", "run_allegro_events_sync", "run_woo_orders_sync",
    "run_parcel_tracking_sync", "run_profit_cache_refresh", "run_allegro_fulfillment_sync",
    "run_returns_sync", "run_invoice_processing", "run_notification_retry",
    "run_unpaid_auto_cancel", "run_allegro_ratings_snapshot", "run_daily_offer_and_promo_sync",
]


def test_kazdy_krok_rusza_mimo_bledow(app, monkeypatch, caplog):
    started = []

    def failing(name):
        def step(self, *args):
            started.append(name)
            raise RuntimeError(name)
        return step

    for name in STEPS:
        monkeypatch.setattr(OrderSyncCycle, name, failing(name))
    with caplog.at_level(logging.ERROR):
        OrderSyncCycle(logger=logging.getLogger("cykl"), callbacks=MagicMock()).run(app)
    assert started == STEPS
    assert all(name in caplog.text for name in STEPS)
