"""Testy _sync_from_allegro_events() z order_sync_scheduler."""
from unittest.mock import patch


from magazyn.db import get_session
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.order_sync_scheduler import _sync_from_allegro_events
from magazyn.settings_store import settings_store


# --- Inicjalizacja kursora ---


def test_sync_events_init_cursor(app):
    """Przy braku kursora - inicjalizacja na najnowszym zdarzeniu."""
    with app.app_context():
        # Upewnij sie ze nie ma kursora
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": None})

        with patch(
            "magazyn.services.order_events_sync.fetch_event_stats",
            return_value={"latestEvent": {"id": "evt-init-999"}},
        ):
            stats = _sync_from_allegro_events(app)

        assert stats["events_fetched"] == 0
        assert stats["errors"] == 0
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-init-999"


def test_sync_events_init_cursor_error(app):
    """Blad przy inicjalizacji kursora."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": None})

        with patch(
            "magazyn.services.order_events_sync.fetch_event_stats",
            side_effect=RuntimeError("Token error"),
        ):
            stats = _sync_from_allegro_events(app)

        assert stats["errors"] == 1
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") is None


# --- Brak nowych zdarzen ---


def test_sync_events_no_new_events(app):
    """Brak nowych zdarzen - kursor sie nie zmienia."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-100"})

        with patch(
            "magazyn.services.order_events_sync.fetch_order_events",
            return_value={"events": []},
        ):
            stats = _sync_from_allegro_events(app)

        assert stats["events_fetched"] == 0
        assert stats["orders_synced"] == 0
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-100"


# --- Przetwarzanie zdarzen ---


def _make_event(event_id, event_type, checkout_form_id):
    return {
        "id": event_id,
        "type": event_type,
        "occurredAt": "2026-03-24T10:00:00Z",
        "order": {"checkoutForm": {"id": checkout_form_id}},
    }


def test_sync_events_ready_for_processing(app):
    """Zdarzenie READY_FOR_PROCESSING syncuje zamowienie."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-100"})

        _add_order("allegro_cf-uuid-1")
        events = [_make_event("evt-101", "READY_FOR_PROCESSING", "cf-uuid-1")]

        with patch(
            "magazyn.services.order_events_sync.fetch_order_events",
            return_value={"events": events},
        ), patch(
            "magazyn.services.order_events_sync.fetch_allegro_order_detail",
            return_value={"id": "cf-uuid-1", "lineItems": [], "buyer": {}, "payment": {}, "delivery": {}},
        ) as mock_detail, patch(
            "magazyn.services.order_events_sync.parse_allegro_order_to_data",
            return_value={"order_id": "allegro_cf-uuid-1", "external_order_id": "cf-uuid-1"},
        ) as mock_parse, patch(
            "magazyn.services.order_events_sync.sync_order_from_data",
        ) as mock_sync, patch(
            "magazyn.services.order_events_sync.get_allegro_internal_status",
            return_value="pobrano",
        ) as mock_status, patch(
            "magazyn.services.order_events_sync.apply_external_status",
        ) as mock_add_status:
            stats = _sync_from_allegro_events(app)

        assert stats["events_fetched"] == 1
        assert stats["orders_synced"] == 1
        mock_detail.assert_called_once_with("cf-uuid-1")
        mock_parse.assert_called_once()
        mock_status.assert_called_once()
        mock_sync.assert_called_once()
        mock_add_status.assert_called_once()
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-101"


def test_sync_events_bought_imports_unpaid_order(app):
    """Zdarzenie BOUGHT importuje nieoplacone zamowienie."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-150"})

        _add_order("allegro_cf-uuid-unpaid")
        events = [_make_event("evt-151", "BOUGHT", "cf-uuid-unpaid")]

        with patch(
            "magazyn.services.order_events_sync.fetch_order_events",
            return_value={"events": events},
        ), patch(
            "magazyn.services.order_events_sync.fetch_allegro_order_detail",
            return_value={"id": "cf-uuid-unpaid", "lineItems": [], "buyer": {}, "payment": {}, "delivery": {}},
        ), patch(
            "magazyn.services.order_events_sync.parse_allegro_order_to_data",
            return_value={"order_id": "allegro_cf-uuid-unpaid", "external_order_id": "cf-uuid-unpaid"},
        ), patch(
            "magazyn.services.order_events_sync.sync_order_from_data",
        ) as mock_sync, patch(
            "magazyn.services.order_events_sync.get_allegro_internal_status",
            return_value="nieoplacone",
        ), patch(
            "magazyn.services.order_events_sync.apply_external_status",
        ) as mock_add_status:
            stats = _sync_from_allegro_events(app)

        assert stats["orders_synced"] == 1
        mock_sync.assert_called_once()
        assert mock_add_status.call_args.args[2] == "nieoplacone"


def _add_order(order_id, *statuses):
    with get_session() as db:
        db.add(Order(order_id=order_id, platform="allegro"))
        db.flush()
        for status in statuses:
            db.add(OrderStatusLog(order_id=order_id, status=status))


def _statuses(order_id):
    with get_session() as db:
        rows = db.query(OrderStatusLog).filter_by(order_id=order_id).order_by(OrderStatusLog.id)
        return [row.status for row in rows]


def _run(app, events, *, import_error=None):
    """Prawdziwa baza, zaslepione tylko API Allegro i zapis nowego zamowienia."""
    module = "magazyn.services.order_events_sync"

    def fake_sync(db, data):
        if import_error and data["order_id"] in import_error:
            raise RuntimeError("blad importu")
        if db.get(Order, data["order_id"]) is None:
            db.add(Order(order_id=data["order_id"], platform="allegro"))
            db.flush()

    with patch(f"{module}.fetch_order_events", return_value={"events": events}), patch(
        f"{module}.fetch_allegro_order_detail", side_effect=lambda form_id: {"id": form_id}
    ), patch(
        f"{module}.parse_allegro_order_to_data",
        side_effect=lambda detail: {"order_id": f"allegro_{detail['id']}"},
    ), patch(f"{module}.sync_order_from_data", side_effect=fake_sync), patch(
        f"{module}.get_allegro_internal_status", return_value="pobrano"
    ), patch(f"{module}.send_critical_alert") as alert:
        return _sync_from_allegro_events(app), alert


def test_sync_events_cancelled(app):
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-200"})
        _add_order("allegro_cf-uuid-2", "pobrano")

        stats, _ = _run(app, [_make_event("evt-201", "BUYER_CANCELLED", "cf-uuid-2")])

        assert stats["orders_cancelled"] == 1
        assert _statuses("allegro_cf-uuid-2") == ["pobrano", "anulowano"]
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-201"


def test_cancel_of_unknown_order_does_not_block_the_rest(app):
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-210"})

        stats, _ = _run(app, [
            _make_event("evt-211", "BUYER_CANCELLED", "cf-nieznane"),
            _make_event("evt-212", "READY_FOR_PROCESSING", "cf-dalej"),
        ])

        assert stats["errors"] == 0
        assert _statuses("allegro_cf-dalej") == ["pobrano"]
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-212"


def test_failed_import_is_retried_and_does_not_block_others(app):
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-220"})
        events = [
            _make_event("evt-221", "READY_FOR_PROCESSING", "cf-ok1"),
            _make_event("evt-222", "READY_FOR_PROCESSING", "cf-zly"),
            _make_event("evt-223", "READY_FOR_PROCESSING", "cf-ok2"),
        ]

        stats, alert = _run(app, events, import_error={"allegro_cf-zly"})

        assert stats["errors"] == 1
        assert _statuses("allegro_cf-ok2") == ["pobrano"]
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-221"
        alert.assert_not_called()

        stats, _ = _run(app, events[1:])
        assert stats["orders_synced"] == 1
        assert _statuses("allegro_cf-zly") == ["pobrano"]
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-223"


def test_later_event_of_same_order_repairs_failed_one(app):
    """Nieudany BOUGHT nie oznacza zamowienia jako pobranego."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-230"})
        events = [
            _make_event("evt-231", "BOUGHT", "cf-drugi"),
            _make_event("evt-232", "READY_FOR_PROCESSING", "cf-drugi"),
        ]

        class FailsOnce(set):
            def __contains__(self, item):
                return bool(self) and self.pop() == item

        stats, _ = _run(app, events, import_error=FailsOnce({"allegro_cf-drugi"}))

        assert stats["orders_synced"] == 1
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-232"


def test_event_is_abandoned_with_alert_after_max_attempts(app):
    from magazyn.services.order_events_sync import MAX_EVENT_ATTEMPTS

    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-240"})
        events = [_make_event("evt-241", "READY_FOR_PROCESSING", "cf-trup")]
        for _ in range(MAX_EVENT_ATTEMPTS - 1):
            _, alert = _run(app, events, import_error={"allegro_cf-trup"})
            alert.assert_not_called()
            assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-240"

        _, alert = _run(app, events, import_error={"allegro_cf-trup"})
        alert.assert_called_once()
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-241"


def test_sync_events_dedup_same_checkout_form(app):
    """Duplikaty zdarzen dla tego samego zamowienia sa pomijane."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-300"})

        _add_order("allegro_cf-uuid-3")
        events = [
            _make_event("evt-301", "READY_FOR_PROCESSING", "cf-uuid-3"),
            _make_event("evt-302", "READY_FOR_PROCESSING", "cf-uuid-3"),
        ]

        with patch(
            "magazyn.services.order_events_sync.fetch_order_events",
            return_value={"events": events},
        ), patch(
            "magazyn.services.order_events_sync.fetch_allegro_order_detail",
            return_value={"id": "cf-uuid-3", "lineItems": [], "buyer": {}, "payment": {}, "delivery": {}},
        ), patch(
            "magazyn.services.order_events_sync.parse_allegro_order_to_data",
            return_value={"order_id": "allegro_cf-uuid-3", "external_order_id": "cf-uuid-3"},
        ), patch(
            "magazyn.services.order_events_sync.sync_order_from_data",
        ) as mock_sync, patch(
            "magazyn.services.order_events_sync.get_allegro_internal_status",
            return_value="pobrano",
        ), patch(
            "magazyn.services.order_events_sync.apply_external_status",
        ):
            stats = _sync_from_allegro_events(app)

        assert stats["orders_synced"] == 1
        assert stats["orders_skipped"] == 1
        mock_sync.assert_called_once()


def test_sync_events_dedup_import_types_for_same_checkout_form(app):
    """Rozne eventy zakupowe tego samego checkout-form syncujemy tylko raz."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-350"})

        _add_order("allegro_cf-uuid-35")
        events = [
            _make_event("evt-351", "BOUGHT", "cf-uuid-35"),
            _make_event("evt-352", "FILLED_IN", "cf-uuid-35"),
            _make_event("evt-353", "READY_FOR_PROCESSING", "cf-uuid-35"),
        ]

        with patch(
            "magazyn.services.order_events_sync.fetch_order_events",
            return_value={"events": events},
        ), patch(
            "magazyn.services.order_events_sync.fetch_allegro_order_detail",
            return_value={"id": "cf-uuid-35", "lineItems": [], "buyer": {}, "payment": {}, "delivery": {}},
        ), patch(
            "magazyn.services.order_events_sync.parse_allegro_order_to_data",
            return_value={"order_id": "allegro_cf-uuid-35", "external_order_id": "cf-uuid-35"},
        ), patch(
            "magazyn.services.order_events_sync.sync_order_from_data",
        ) as mock_sync, patch(
            "magazyn.services.order_events_sync.get_allegro_internal_status",
            return_value="pobrano",
        ), patch(
            "magazyn.services.order_events_sync.apply_external_status",
        ):
            stats = _sync_from_allegro_events(app)

        assert stats["orders_synced"] == 1
        assert stats["orders_skipped"] == 2
        mock_sync.assert_called_once()


def test_sync_events_mixed_types(app):
    """Mieszane typy zdarzen - importy i anulowanie."""
    with app.app_context():
        settings_store.update({"ALLEGRO_LAST_EVENT_ID": "evt-400"})

        _add_order("allegro_cf-uuid-6", "pobrano")
        _add_order("allegro_cf-uuid-4")
        _add_order("allegro_cf-uuid-5")
        _add_order("allegro_cf-uuid-7")
        events = [
            _make_event("evt-401", "READY_FOR_PROCESSING", "cf-uuid-4"),
            _make_event("evt-402", "BOUGHT", "cf-uuid-5"),
            _make_event("evt-403", "BUYER_CANCELLED", "cf-uuid-6"),
            _make_event("evt-404", "FILLED_IN", "cf-uuid-7"),
        ]

        with patch(
            "magazyn.services.order_events_sync.fetch_order_events",
            return_value={"events": events},
        ), patch(
            "magazyn.services.order_events_sync.fetch_allegro_order_detail",
            return_value={"id": "cf-uuid-4", "lineItems": [], "buyer": {}, "payment": {}, "delivery": {}},
        ), patch(
            "magazyn.services.order_events_sync.parse_allegro_order_to_data",
            return_value={"order_id": "allegro_cf-uuid-4", "external_order_id": "cf-uuid-4"},
        ), patch(
            "magazyn.services.order_events_sync.sync_order_from_data",
        ), patch(
            "magazyn.services.order_events_sync.get_allegro_internal_status",
            return_value="pobrano",
        ), patch(
            "magazyn.services.order_events_sync.apply_external_status",
        ):
            stats = _sync_from_allegro_events(app)

        assert stats["events_fetched"] == 4
        assert stats["orders_synced"] == 3
        assert stats["orders_cancelled"] == 1
        assert stats["orders_skipped"] == 0
        assert settings_store.get("ALLEGRO_LAST_EVENT_ID") == "evt-404"
