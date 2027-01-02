"""Kolejka druku na prawdziwej bazie: nic nie ginie i nic nie drukuje sie drugi raz."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from magazyn.db import db_connect, get_session
from magazyn.models.orders import Order, OrderStatusLog
from magazyn.services.order_labels import reprint_order_labels
from magazyn.services.print_agent_errors import PrintError, PrintOutcomeUnknown
from magazyn.services.print_agent_queue import PrintQueueProcessor
from magazyn.services.print_agent_storage import PrintAgentStorage

NOW = datetime(2026, 10, 20, 12, 0)


@pytest.fixture
def storage(app):
    store = PrintAgentStorage(
        logger=logging.getLogger("test"),
        now=lambda: NOW,
        handle_readonly_error=lambda *_: False,
    )
    store.ensure_db()
    return store


def _add_order(order_id, status="pobrano"):
    with get_session() as db:
        db.add(Order(order_id=order_id, platform="allegro", date_add=int(time.time())))
        db.flush()
        db.add(OrderStatusLog(order_id=order_id, status=status))


def _enqueue(storage, order_id, labels=("TEFCRUw=",)):
    _add_order(order_id)
    storage.enqueue_order(
        order_id, {"customer": "Jan", "delivery_package_nr": "WB1"}, [(x, "pdf") for x in labels]
    )


def _status(order_id):
    with get_session() as db:
        return [
            (row.status, row.notes)
            for row in db.query(OrderStatusLog).filter_by(order_id=order_id).order_by(OrderStatusLog.id)
        ][-1]


def _queue(storage):
    return [(i["order_id"], i["label_data"], i["status"], i["retry_count"]) for i in storage.load_queue()]


def _processor(storage, **overrides):
    values = {
        "logger": Mock(),
        "is_quiet_time": lambda: False,
        "load_queue": storage.load_queue,
        "claim": storage.claim_queued_print,
        "print_started_at": storage.print_started_at,
        "return_to_queue": storage.return_to_queue,
        "remove_from_queue": storage.remove_from_queue,
        "notify_messenger": Mock(),
        "print_label": Mock(),
        "errors_total": Mock(),
        "now": lambda: NOW,
        "alert": Mock(),
    }
    values.update(overrides)
    return PrintQueueProcessor(**values)


def test_etykieta_i_oznaczenie_zapisuja_sie_razem(storage):
    _enqueue(storage, "allegro_1")
    assert _queue(storage) == [("allegro_1", "TEFCRUw=", "queued", 0)]
    assert [o["order_id"] for o in storage.load_printed_orders()] == ["allegro_1"]
    assert _status("allegro_1")[0] == "wydrukowano"


def test_blad_zapisu_statusu_cofa_etykiete_i_oznaczenie(storage, monkeypatch):
    _add_order("allegro_1")
    monkeypatch.setattr(
        "magazyn.services.order_status.add_order_status", Mock(side_effect=RuntimeError("baza"))
    )
    with pytest.raises(RuntimeError):
        storage.enqueue_order("allegro_1", {}, [("TEFCRUw=", "pdf")])
    assert _queue(storage) == []
    assert storage.load_printed_orders() == []


def test_druk_zdejmuje_z_kolejki_i_powiadamia_raz(storage):
    _enqueue(storage, "allegro_1", ["QQ==", "Qg=="])
    processor = _processor(storage)
    processor.process()
    processor.process()
    assert [c.args[0] for c in processor.print_label.call_args_list] == ["QQ==", "Qg=="]
    processor.notify_messenger.assert_called_once()
    assert _queue(storage) == []


def test_cisza_nocna_nic_nie_drukuje(storage):
    _enqueue(storage, "allegro_1")
    processor = _processor(storage, is_quiet_time=lambda: True)
    processor.process()
    processor.print_label.assert_not_called()
    assert len(_queue(storage)) == 1


def test_zajete_zamowienie_drukuje_tylko_jeden_proces(storage):
    _enqueue(storage, "allegro_1")
    assert storage.claim_queued_print("allegro_1") is True
    assert storage.claim_queued_print("allegro_1") is False


def test_ponowienie_drukuje_tylko_brakujaca_etykiete(storage):
    _enqueue(storage, "allegro_1", ["QQ==", "Qg=="])
    _processor(storage, print_label=Mock(side_effect=[None, PrintError("papier")])).process()
    assert _queue(storage) == [("allegro_1", "Qg==", "queued", 1)]
    processor = _processor(storage)
    processor.process()
    processor.print_label.assert_called_once_with("Qg==", "pdf", "allegro_1")


def test_wyczerpane_proby_daja_blad_druku_i_alert(storage):
    _enqueue(storage, "allegro_1")
    fail = Mock(side_effect=PrintError("drukarka offline"))
    alert = Mock()
    for _ in range(12):
        _processor(storage, print_label=fail, alert=alert).process()
    assert fail.call_count == 10
    status, notes = _status("allegro_1")
    assert status == "blad_druku" and "drukarka offline" in notes
    alert.assert_called_once()
    assert _queue(storage) == []


def test_niepewny_wydruk_nie_jest_ponawiany(storage):
    _enqueue(storage, "allegro_1")
    processor = _processor(storage, print_label=Mock(side_effect=PrintOutcomeUnknown("lpstat")))
    processor.process()
    processor.process()
    processor.print_label.assert_called_once()
    processor.alert.assert_called_once()
    assert _status("allegro_1")[0] == "blad_druku"


def test_restart_w_trakcie_druku_daje_alert_zamiast_ciszy(storage):
    _enqueue(storage, "allegro_1")
    storage.claim_queued_print("allegro_1")

    fresh = _processor(storage, now=lambda: NOW + timedelta(minutes=5))
    fresh.process()
    fresh.alert.assert_not_called()
    assert len(_queue(storage)) == 1

    stale = _processor(storage, now=lambda: NOW + timedelta(minutes=11))
    stale.process()
    stale.print_label.assert_not_called()
    stale.alert.assert_called_once()
    assert _status("allegro_1")[0] == "blad_druku"
    assert _queue(storage) == []


def test_blad_jednego_zamowienia_nie_zatrzymuje_kolejki(storage):
    _enqueue(storage, "allegro_1", ["QQ=="])
    _enqueue(storage, "allegro_2", ["Qg=="])
    claim = Mock(side_effect=[RuntimeError("baza"), True])
    processor = _processor(storage, claim=claim)
    processor.process()
    processor.print_label.assert_called_once_with("Qg==", "pdf", "allegro_2")


@pytest.fixture
def printing(monkeypatch):
    """Drukarka i przesylki widziane przez ponowny wydruk."""
    from magazyn.services import label_agent_integrations

    fake = SimpleNamespace(
        print_label=Mock(), get_order_packages=Mock(return_value=[]), get_label=Mock()
    )
    for name, function in vars(fake).items():
        monkeypatch.setattr(label_agent_integrations, name, function)
    return fake


def _agent(storage):
    return SimpleNamespace(storage=storage)


def test_ponowny_wydruk_nie_kasuje_etykiet_dodanych_w_trakcie(storage, printing):
    _enqueue(storage, "allegro_1", ["QQ=="])

    printing.print_label.side_effect = lambda *_: _enqueue(storage, "allegro_2", ["Qg=="])

    assert reprint_order_labels("allegro_1", _agent(storage)).printed
    assert _queue(storage) == [("allegro_2", "Qg==", "queued", 0)]


def test_nieudany_ponowny_wydruk_zostawia_etykiete_w_kolejce(storage, printing):
    _enqueue(storage, "allegro_1")
    printing.print_label.side_effect = PrintError("x")
    with pytest.raises(PrintError):
        reprint_order_labels("allegro_1", _agent(storage))
    assert _queue(storage) == [("allegro_1", "TEFCRUw=", "queued", 0)]


def test_ponowny_wydruk_gdy_agent_juz_drukuje(storage, printing):
    _enqueue(storage, "allegro_1")
    storage.claim_queued_print("allegro_1")
    agent = _agent(storage)
    assert reprint_order_labels("allegro_1", agent).printed is False
    printing.print_label.assert_not_called()


def test_ponowny_wydruk_etykiety_inpost_ze_sklepu(storage, printing):
    _add_order("woo_1", status="blad_druku")
    agent = _agent(storage)
    printing.get_order_packages.return_value = [
        {"shipment_id": "700", "label_pdf_b64": "QQ==", "label_ext": "pdf"}
    ]
    assert reprint_order_labels("woo_1", agent).printed
    printing.print_label.assert_called_once_with(agent, "QQ==", "pdf", "woo_1")
    printing.get_label.assert_not_called()
    assert _status("woo_1")[0] == "wydrukowano"


def test_powtorzona_etykieta_drukuje_sie_raz(storage):
    _enqueue(storage, "allegro_1")
    with db_connect() as conn:
        conn.execute(text(
            "INSERT INTO label_queue(order_id, label_data, ext, status, retry_count) "
            "VALUES ('allegro_1', 'TEFCRUw=', 'pdf', 'queued', 0)"
        ))
    processor = _processor(storage)
    processor.process()
    processor.print_label.assert_called_once()
    assert _queue(storage) == []
