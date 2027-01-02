"""Testy modulu allegro_api/events.py - polling dziennika zdarzen Allegro."""
from unittest.mock import patch, MagicMock


from magazyn.allegro_api.events import (
    fetch_order_events,
    fetch_event_stats,
    ACTIONABLE_EVENT_TYPES,
)


def _mock_response(data, status_code=200):
    """Tworzy mock odpowiedzi HTTP."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = data
    resp.headers = {}
    resp.raise_for_status.return_value = None
    return resp


# --- fetch_order_events ---


@patch("magazyn.allegro_api.events.allegro_request")
def test_fetch_order_events_basic(mock_request):
    """Podstawowe wywolanie bez parametrow."""
    events_data = {
        "events": [
            {
                "id": "event-001",
                "type": "READY_FOR_PROCESSING",
                "occurredAt": "2026-03-24T10:00:00Z",
                "order": {"checkoutForm": {"id": "cf-uuid-1"}},
            }
        ]
    }
    mock_request.return_value = _mock_response(events_data)

    result = fetch_order_events()

    assert result == events_data
    assert len(result["events"]) == 1
    mock_request.assert_called_once()
    call_kwargs = mock_request.call_args
    assert call_kwargs.kwargs["params"]["limit"] == 1000


@patch("magazyn.allegro_api.events.allegro_request")
def test_fetch_order_events_with_from_id(mock_request):
    """Wywolanie z parametrem from_event_id (inkrementalne)."""
    mock_request.return_value = _mock_response({"events": []})

    fetch_order_events(from_event_id="event-100")

    call_kwargs = mock_request.call_args
    assert call_kwargs.kwargs["params"]["from"] == "event-100"


@patch("magazyn.allegro_api.events.allegro_request")
def test_fetch_order_events_with_types_filter(mock_request):
    """Wywolanie z filtrem typow zdarzen."""
    mock_request.return_value = _mock_response({"events": []})

    fetch_order_events(event_types=["READY_FOR_PROCESSING", "BUYER_CANCELLED"])

    call_kwargs = mock_request.call_args
    assert call_kwargs.kwargs["params"]["type"] == ["READY_FOR_PROCESSING", "BUYER_CANCELLED"]


@patch("magazyn.allegro_api.events.allegro_request")
def test_fetch_order_events_limit_clamped(mock_request):
    """Limit jest ograniczany do zakresu 1-1000."""
    mock_request.return_value = _mock_response({"events": []})

    fetch_order_events(limit=5000)
    assert mock_request.call_args.kwargs["params"]["limit"] == 1000

    fetch_order_events(limit=0)
    assert mock_request.call_args.kwargs["params"]["limit"] == 1


# --- fetch_event_stats ---


@patch("magazyn.allegro_api.events.allegro_request")
def test_fetch_event_stats(mock_request):
    """Pobranie statystyk zdarzen."""
    stats_data = {
        "latestEvent": {
            "id": "event-999",
            "occurredAt": "2026-03-24T12:00:00Z",
        }
    }
    mock_request.return_value = _mock_response(stats_data)

    result = fetch_event_stats()

    assert result["latestEvent"]["id"] == "event-999"
    call_args = mock_request.call_args
    assert "order/event-stats" in call_args.args[1]


# --- ACTIONABLE_EVENT_TYPES ---


def test_actionable_event_types():
    """Sprawdz ze kluczowe typy zdarzen sa w zbiorze."""
    assert "BOUGHT" in ACTIONABLE_EVENT_TYPES
    assert "FILLED_IN" in ACTIONABLE_EVENT_TYPES
    assert "READY_FOR_PROCESSING" in ACTIONABLE_EVENT_TYPES
    assert "BUYER_CANCELLED" in ACTIONABLE_EVENT_TYPES
    assert "AUTO_CANCELLED" in ACTIONABLE_EVENT_TYPES
    assert "FULFILLMENT_STATUS_CHANGED" in ACTIONABLE_EVENT_TYPES
