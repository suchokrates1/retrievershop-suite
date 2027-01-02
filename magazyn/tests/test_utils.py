import json
import pytest

from magazyn.db import sqlite_connect
from magazyn.parsing import parse_product_info
from magazyn.services.print_agent_config import ConfigError, parse_time_str
from magazyn.services.print_agent_shipments import shorten_product_name


def get_bl():
    import importlib
    import magazyn.label_agent as bl
    import magazyn.services.print_agent_runtime as print_agent_runtime

    bl = importlib.reload(bl)
    print_agent_runtime = importlib.reload(print_agent_runtime)
    bl.agent = print_agent_runtime.agent
    return bl


def test_shorten_product_name():
    assert shorten_product_name("one two three four") == "one three four"
    assert shorten_product_name("one two") == "one two"


def test_is_quiet_time(monkeypatch):
    bl = get_bl()
    agent = bl.agent
    import datetime as dt

    class DummyDateTime:
        current = dt.datetime(2023, 1, 1, 0, 0)
        seen_tz = None

        @classmethod
        def now(cls, tz=None):
            cls.seen_tz = tz
            return cls.current

    monkeypatch.setattr(bl, "ZoneInfo", lambda tz: f"zone-{tz}")
    monkeypatch.setattr(bl, "datetime", DummyDateTime)
    agent.config = agent.config.with_updates(
        quiet_hours_start=parse_time_str("10:00"),
        quiet_hours_end=parse_time_str("22:00"),
        timezone="Test/Zone",
    )

    DummyDateTime.current = dt.datetime(2023, 1, 1, 11, 0)
    assert agent.is_quiet_time() is True
    assert DummyDateTime.seen_tz == "zone-Test/Zone"

    DummyDateTime.current = dt.datetime(2023, 1, 1, 23, 0)
    assert agent.is_quiet_time() is False

    agent.config = agent.config.with_updates(
        quiet_hours_start=parse_time_str("22:00"),
        quiet_hours_end=parse_time_str("08:00"),
    )

    DummyDateTime.current = dt.datetime(2023, 1, 1, 23, 0)
    assert agent.is_quiet_time() is True

    DummyDateTime.current = dt.datetime(2023, 1, 1, 7, 0)
    assert agent.is_quiet_time() is True

    DummyDateTime.current = dt.datetime(2023, 1, 1, 12, 0)
    assert agent.is_quiet_time() is False


def test_mark_and_load_printed(tmp_path, monkeypatch):
    bl = get_bl()
    agent = bl.agent
    db = tmp_path / "test.db"
    agent.config = agent.config.with_updates(db_file=str(db))
    agent._configure_db_engine()
    agent.storage.ensure_db()
    agent.storage.mark_as_printed("abc", {"name": "P", "color": "C", "size": "S"})
    orders = agent.storage.load_printed_orders()
    assert any(o["order_id"] == "abc" for o in orders)
    assert orders[0]["last_order_data"]["name"] == "P"


def test_mark_as_printed_deduplicates(tmp_path, monkeypatch):
    bl = get_bl()
    agent = bl.agent
    db = tmp_path / "test_dupes.db"
    agent.config = agent.config.with_updates(db_file=str(db))
    agent._configure_db_engine()
    agent.storage.ensure_db()

    import datetime as dt

    class DummyDateTime(dt.datetime):
        ts = dt.datetime.fromisoformat("2023-01-01T00:00:00")

        @classmethod
        def now(cls, tz=None):
            return cls.ts

    monkeypatch.setattr(bl, "datetime", DummyDateTime)

    agent.storage.mark_as_printed("xyz")
    first = {o["order_id"]: o["printed_at"] for o in agent.storage.load_printed_orders()}[
        "xyz"
    ]

    DummyDateTime.ts = dt.datetime.fromisoformat("2024-02-02T00:00:00")
    agent.storage.mark_as_printed("xyz")
    second = {
        o["order_id"]: o["printed_at"] for o in agent.storage.load_printed_orders()
    }["xyz"]

    assert first == second


def test_load_printed_orders_sorted(tmp_path, monkeypatch):
    bl = get_bl()
    agent = bl.agent
    db = tmp_path / "sorted.db"
    agent.config = agent.config.with_updates(db_file=str(db))
    agent._configure_db_engine()
    agent.storage.ensure_db()

    import datetime as dt

    class DummyDateTime(dt.datetime):
        ts = dt.datetime.fromisoformat("2023-01-01T00:00:00")

        @classmethod
        def now(cls, tz=None):
            return cls.ts

    monkeypatch.setattr(bl, "datetime", DummyDateTime)

    agent.storage.mark_as_printed("1")
    DummyDateTime.ts = dt.datetime.fromisoformat("2023-01-02T00:00:00")
    agent.storage.mark_as_printed("2")

    orders = agent.storage.load_printed_orders()
    ids = [o["order_id"] for o in orders]
    assert ids == ["2", "1"]


def test_validate_env_missing_page_access_token(monkeypatch):
    bl = get_bl()
    agent = bl.agent
    agent.config = agent.config.with_updates(
        page_access_token="",
        recipient_id="x",
    )
    with pytest.raises(ConfigError):
        agent.validate_env()


def test_load_queue_handles_corrupted_json(tmp_path, monkeypatch):
    bl = get_bl()
    agent = bl.agent
    db = tmp_path / "queue_bad.db"
    agent.config = agent.config.with_updates(db_file=str(db))
    agent._configure_db_engine()
    agent.storage.ensure_db()
    conn = sqlite_connect(db)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO label_queue(order_id, label_data, ext, last_order_data) VALUES (?,?,?,?)",
        ("1", "xxx", "pdf", "{bad json"),
    )
    conn.commit()
    conn.close()
    items = agent.storage.load_queue()
    assert items[0]["last_order_data"] == {}
    assert items[0]["status"] == "queued"


def test_ensure_db_migrates_wrong_name(tmp_path, monkeypatch):
    bl = get_bl()
    agent = bl.agent
    db = tmp_path / "mig.db"
    agent.config = agent.config.with_updates(db_file=str(db))
    agent._configure_db_engine()
    agent.storage.ensure_db()
    conn = sqlite_connect(db)
    cur = conn.cursor()
    bad = {
        "name": "John Doe",
        "customer": "John Doe",
        "products": [{"name": "Widget Blue XL"}],
    }
    cur.execute(
        "INSERT INTO printed_orders(order_id, printed_at, last_order_data) VALUES (?,?,?)",
        ("1", "2023-01-01T00:00:00", json.dumps(bad)),
    )
    conn.commit()
    conn.close()
    agent.storage.ensure_db()
    orders = agent.storage.load_printed_orders()
    data = orders[0]["last_order_data"]
    assert data["name"] == "Widget Blue"
    assert data.get("color", "") == ""
    assert data["size"] == "XL"


def test_parse_product_info_color_only():
    item = {"name": "Smycz dla psa czerwony"}
    name, size, color = parse_product_info(item)
    assert name == "Smycz dla psa Truelove"
    assert size == "Uniwersalny"
    assert color.lower() == "czerwony"


def test_parse_product_info_color_orange():
    item = {"name": "Zabawka dla psa pomarańczowy"}
    name, size, color = parse_product_info(item)
    assert name == "Zabawka dla psa"
    assert size == "Uniwersalny"
    assert color.lower() == "pomarańczowy"


def test_parse_product_info_size_and_color_from_name():
    item = {"name": "Szelki dla psa Truelove Front Line Premium XL czarne"}
    name, size, color = parse_product_info(item)
    assert size == "XL"
    assert color.lower() == "czarny"


def test_parse_product_info_alias():
    item = {
        "name": "Szelki dla psa Truelove Front Line Premium Tropical L turkusowe"
    }
    name, size, color = parse_product_info(item)
    assert name == "Szelki dla psa Truelove Tropical"
    assert size == "L"
    assert color.lower() == "turkusowy"
