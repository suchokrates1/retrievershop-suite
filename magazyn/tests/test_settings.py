import os
import re
from collections import OrderedDict
from urllib.parse import parse_qs, urlparse

import magazyn.config as cfg
from magazyn.settings_store import settings_store


def _extract_input(html, name):
    pattern = re.compile(
        rf"<input[^>]*name=\"{re.escape(name)}\"[^>]*>", re.IGNORECASE | re.DOTALL
    )
    match = pattern.search(html)
    assert match is not None, f"Input for {name} not found in HTML"
    return match.group(0)


def test_settings_store_rejects_unrelated_sqlite_engine(tmp_path):
    from sqlalchemy import create_engine
    from magazyn.domain.settings_persistence import _same_database

    engine = create_engine(f"sqlite:///{tmp_path / 'first.db'}", future=True)

    assert _same_database(engine, tmp_path / "first.db") is True
    assert _same_database(engine, tmp_path / "second.db") is False


def test_settings_list_all_keys(app_mod, client, login):
    settings_store.reload()
    resp = client.get("/settings")
    assert resp.status_code == 200
    text = resp.get_data(as_text=True)
    values = app_mod.load_settings()
    from magazyn.sales import _sales_keys
    from magazyn.env_info import ENV_INFO

    sales_keys = _sales_keys(values)
    for key in values.keys():
        label = ENV_INFO.get(key, (key, None))[0]
        if key in sales_keys:
            assert label not in text
        else:
            assert label in text


def test_store_populates_database_when_empty(app_mod):
    from magazyn.db import get_session
    from sqlalchemy import text

    with get_session() as session:
        session.execute(text("DELETE FROM app_settings"))
        session.commit()

    settings_store.reload()
    values = settings_store.as_ordered_dict(include_hidden=True)

    assert values


def test_sensitive_tokens_render_as_password(app_mod, client, login):
    settings_store.reload()
    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    for key in [
        "PAGE_ACCESS_TOKEN",
        "ALLEGRO_CLIENT_SECRET",
        "ALLEGRO_ACCESS_TOKEN",
        "ALLEGRO_REFRESH_TOKEN",
    ]:
        field_html = _extract_input(html, key)
        assert (
            'type="password"' in field_html.lower()
            or ':type="show' in field_html.lower()
        )


def test_settings_post_updates_store(app_mod, client, login, monkeypatch):
    reloaded = {"called": False}
    monkeypatch.setattr(
        app_mod.label_agent,
        "reload_config",
        lambda: reloaded.update(called=True),
    )
    values = app_mod.load_settings(include_hidden=True)
    from magazyn.sales import _sales_keys

    for skey in _sales_keys(values):
        values.pop(skey, None)
    values["QUIET_HOURS_START"] = "10:00"
    values["QUIET_HOURS_END"] = "22:00"
    values["PAGE_ACCESS_TOKEN"] = "val0"
    resp = client.post("/settings", data=values)
    assert resp.status_code == 302
    stored = settings_store.as_ordered_dict(include_hidden=True)
    assert stored["PAGE_ACCESS_TOKEN"] == "val0"
    assert reloaded["called"] is True


def test_weekly_reports_setting_saved(app_mod, client, login):
    values = app_mod.load_settings(include_hidden=True)
    assert "ENABLE_WEEKLY_REPORTS" in values
    from magazyn.sales import _sales_keys

    for skey in _sales_keys(values):
        values.pop(skey, None)
    values["ENABLE_WEEKLY_REPORTS"] = "0"
    values["QUIET_HOURS_START"] = "10:00"
    values["QUIET_HOURS_END"] = "22:00"
    resp = client.post("/settings", data=values)
    assert resp.status_code == 302
    stored = settings_store.as_ordered_dict()
    assert stored["ENABLE_WEEKLY_REPORTS"] == "0"


def test_settings_reload_updates_print_agent(app_mod, client, login, monkeypatch):
    values = app_mod.load_settings(include_hidden=True)
    values["PAGE_ACCESS_TOKEN"] = "v0"
    from magazyn.sales import _sales_keys

    for skey in _sales_keys(values):
        values.pop(skey, None)
    values["QUIET_HOURS_START"] = "10:00"
    values["QUIET_HOURS_END"] = "22:00"
    client.post("/settings", data=values)
    assert settings_store.settings.PAGE_ACCESS_TOKEN == "v0"

    settings_store.update({"PAGE_ACCESS_TOKEN": "new0"})
    app_mod.label_agent.reload_config()
    assert app_mod.label_agent.config.page_access_token == "new0"
    cfg.settings = app_mod.label_agent.settings


def test_cups_watchdog_settings_on_page_and_reload_printer(app_mod, client, login):
    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Timeout joba CUPS" in html
    assert "Próby druku CUPS" in html
    assert 'name="CUPS_JOB_TIMEOUT_SECONDS"' in html
    assert 'name="CUPS_PRINT_MAX_ATTEMPTS"' in html

    values = app_mod.load_settings(include_hidden=True)
    from magazyn.sales import _sales_keys

    for skey in _sales_keys(values):
        values.pop(skey, None)
    values["QUIET_HOURS_START"] = "10:00"
    values["QUIET_HOURS_END"] = "22:00"
    values["CUPS_JOB_TIMEOUT_SECONDS"] = "90"
    values["CUPS_PRINT_MAX_ATTEMPTS"] = "3"
    values["CUPS_JOB_POLL_INTERVAL_SECONDS"] = "1"
    resp = client.post("/settings", data=values)
    assert resp.status_code == 302

    stored = settings_store.as_ordered_dict()
    assert stored["CUPS_JOB_TIMEOUT_SECONDS"] == "90"
    assert stored["CUPS_PRINT_MAX_ATTEMPTS"] == "3"
    assert app_mod.label_agent.printer.job_timeout_seconds == 90.0
    assert app_mod.label_agent.printer.max_attempts == 3


def test_extra_keys_display_and_save(app_mod, client, login, monkeypatch):
    settings_store.update({"EXTRA_KEY": "foo"})

    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    from magazyn.env_info import ENV_INFO

    label = ENV_INFO.get("EXTRA_KEY", ("EXTRA_KEY", None))[0]
    assert label in html
    extra_field = _extract_input(html, "EXTRA_KEY")
    assert (
        'type="password"' in extra_field.lower() or ':type="show' in extra_field.lower()
    )

    values = app_mod.load_settings(include_hidden=True)
    values["EXTRA_KEY"] = "bar"
    from magazyn.sales import _sales_keys

    for skey in _sales_keys(values):
        values.pop(skey, None)
    values["QUIET_HOURS_START"] = "10:00"
    values["QUIET_HOURS_END"] = "22:00"
    client.post("/settings", data=values)
    stored = settings_store.as_ordered_dict(include_hidden=True)
    assert stored["EXTRA_KEY"] == "bar"


def test_missing_example_file(app_mod, client, login, tmp_path, monkeypatch):
    from magazyn import settings_io

    monkeypatch.setattr(settings_io, "EXAMPLE_PATH", tmp_path / "no.env.example")
    settings_store.reload()

    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # Flash message should be shown on page when example file missing
    assert "Plik .env.example nie istnieje" in html

    # settings_store still provides stored values as fallback
    values = settings_store.as_ordered_dict()
    assert values is not None  # May be empty but not None


def test_settings_page_shows_allegro_authorize_button(app_mod, client, login):
    resp = client.get("/settings")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Połącz z Allegro" in html
    assert 'action="/allegro/authorize"' in html


def test_fixed_cost_forms_create_and_edit_record(app_mod, client, login):
    from magazyn.models.settings import FixedCost

    resp = client.post(
        "/fixed-costs/add",
        data={"name": "Ksiegowosc", "amount": "199.99", "description": "Miesiecznie"},
    )
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        cost = db.query(FixedCost).filter_by(name="Ksiegowosc").first()
        assert cost is not None
        cost_id = cost.id
        assert str(cost.amount) == "199.99"
        assert cost.description == "Miesiecznie"

    resp = client.post(
        f"/fixed-costs/{cost_id}/edit",
        data={"name": "Biuro", "amount": "249.50", "description": "Najem"},
    )
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        cost = db.get(FixedCost, cost_id)
        assert cost.name == "Biuro"
        assert str(cost.amount) == "249.50"
        assert cost.description == "Najem"

    resp = client.post(
        "/fixed-costs/add",
        data={"name": "Korekta", "amount": "0", "description": ""},
    )
    assert resp.status_code == 302

    with app_mod.get_session() as db:
        zero_cost = db.query(FixedCost).filter_by(name="Korekta").first()
        assert zero_cost is not None
        assert str(zero_cost.amount) == "0.00"


def test_allegro_authorize_redirects_to_provider(app_mod, client, login):
    settings_store.update(
        {
            "ALLEGRO_CLIENT_ID": "client-123",
            "ALLEGRO_REDIRECT_URI": "https://example.com/callback",
        }
    )

    resp = client.post("/allegro/authorize")
    assert resp.status_code == 302
    location = resp.headers["Location"]
    assert location.startswith(app_mod.ALLEGRO_AUTHORIZATION_URL)

    parsed = urlparse(location)
    params = parse_qs(parsed.query)
    assert params["client_id"] == ["client-123"]
    assert params["redirect_uri"] == ["https://example.com/callback"]
    assert params["response_type"] == ["code"]
    state = params.get("state", [""])[0]
    assert state

    with client.session_transaction() as sess:
        assert sess.get("allegro_oauth_state") == state


def test_settings_store_reads_tokens_from_database_url_before_engine(monkeypatch):
    import magazyn.db as db_mod
    import magazyn.settings_store as store_mod

    class DummyRows:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class DummyConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, _query):
            return DummyRows(
                [
                    ("ALLEGRO_ACCESS_TOKEN", "db-access-token", "2026-04-03 10:00:00"),
                    (
                        "ALLEGRO_REFRESH_TOKEN",
                        "db-refresh-token",
                        "2026-04-03 10:00:00",
                    ),
                ]
            )

        def rollback(self):
            return None

    class DummyEngine:
        def __init__(self):
            self.disposed = False

        def connect(self):
            return DummyConnection()

        def dispose(self):
            self.disposed = True

    dummy_engine = DummyEngine()

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@db:5432/magazyn")
    monkeypatch.setattr(db_mod, "engine", None)
    monkeypatch.setattr(
        store_mod.settings_io,
        "load_settings",
        lambda **kwargs: OrderedDict(
            [
                ("DB_PATH", "/tmp/unused.db"),
                ("ALLEGRO_ACCESS_TOKEN", "env-access-token"),
                ("ALLEGRO_REFRESH_TOKEN", "env-refresh-token"),
                ("SECRET_KEY", "secret"),
            ]
        ),
    )
    monkeypatch.setattr(
        store_mod, "create_engine", lambda *args, **kwargs: dummy_engine
    )

    store = store_mod.SettingsStore()

    assert store.get("ALLEGRO_ACCESS_TOKEN") == "db-access-token"
    assert store.get("ALLEGRO_REFRESH_TOKEN") == "db-refresh-token"
    assert dummy_engine.disposed is True


def _count_queries(monkeypatch, store):
    from magazyn.domain.settings_persistence import SettingsDatabaseGateway

    reads = []
    for name in ("load", "fetch_version"):
        original = getattr(SettingsDatabaseGateway, name)

        def counted(self, db_path, _original=original, _name=name):
            reads.append(_name)
            return _original(self, db_path)

        monkeypatch.setattr(SettingsDatabaseGateway, name, counted)
    return reads


def test_seria_odczytow_to_najwyzej_jedno_zapytanie(app, monkeypatch):
    import magazyn.settings_store as store_mod

    store = store_mod.settings_store
    store.get("PRINTER_NAME")
    reads = _count_queries(monkeypatch, store)
    now = [store_mod.time.monotonic() + 100]
    monkeypatch.setattr(store_mod.time, "monotonic", lambda: now[0])

    for _ in range(50):
        store.get("PRINTER_NAME")
    assert reads == ["fetch_version"]

    now[0] += store_mod.CHECK_INTERVAL_SECONDS + 0.1
    store.get("PRINTER_NAME")
    assert reads == ["fetch_version"] * 2


def test_usuniecie_klucza_dociera_do_innego_workera(app, monkeypatch):
    import magazyn.settings_store as store_mod

    monkeypatch.setenv("DB_PATH", app.config.get("DB_PATH") or os.environ["DB_PATH"])
    first, second = store_mod.SettingsStore(), store_mod.SettingsStore()
    first.update({"KLUCZ_TESTOWY": "stary"})
    second.refresh()
    assert second.get("KLUCZ_TESTOWY") == "stary"

    first.update({"KLUCZ_TESTOWY": None})
    os.environ.pop("KLUCZ_TESTOWY", None)
    second.refresh()
    assert not second.get("KLUCZ_TESTOWY")
