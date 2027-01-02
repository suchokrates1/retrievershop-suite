import os
import shutil
import socket

import pytest
from magazyn.factory import create_app
from magazyn.settings_store import settings_store
from magazyn.models.products import Product
from collections import OrderedDict

from sqlalchemy import event
from sqlalchemy.engine import Engine


@event.listens_for(Engine, "connect")
def _fast_test_database(dbapi_connection, _record):
    """Baza testowa zyje jeden test, wiec nie czekamy na zapis na dysk."""
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        dbapi_connection.execute("PRAGMA synchronous=OFF")


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@pytest.fixture(autouse=True, scope="session")
def _no_external_network():
    """Test nie moze trafic do prawdziwego Allegro, Messengera ani sklepu."""
    real = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name and name not in LOCAL_HOSTS:
            raise socket.gaierror(f"Test probowal polaczyc sie z {name}")
        return real(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(socket, "getaddrinfo", local_only)
        yield


def make_product(category="Szelki", brand="Truelove", series=None, color="Czarny"):
    """Helper to create Product instances with new field structure.
    
    Args:
        category: Product category (default: "Szelki")
        brand: Product brand (default: "Truelove")  
        series: Product series (optional)
        color: Product color (default: "Czarny")
    
    Returns:
        Product instance
    """
    return Product(
        category=category,
        brand=brand,
        series=series,
        color=color
    )

@pytest.fixture(scope="session")
def _empty_database(tmp_path_factory):
    """Pusta baza z aktualnym schematem. Kopia jest szybsza niz tworzenie tabel."""
    from sqlalchemy import create_engine

    from magazyn.models.base import Base

    path = tmp_path_factory.mktemp("schema") / "empty.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    return path


@pytest.fixture
def app(tmp_path, monkeypatch, _empty_database):
    """Create and configure a new app instance for each test."""
    # Use an isolated temporary database per test to avoid leaking state
    db_path = tmp_path / "test.db"
    shutil.copyfile(_empty_database, db_path)
    log_path = tmp_path / "test.log"
    lock_path = tmp_path / "agent.lock"

    # Settings should be strings, just like when loaded from a .env file
    test_settings = OrderedDict([
        ("DB_PATH", str(db_path)),
        ("LOG_FILE", str(log_path)),
        ("LOCK_FILE", str(lock_path)),
        ("PAGE_ACCESS_TOKEN", "test-token"),
        ("ALLEGRO_ACCESS_TOKEN", ""),
        ("ALLEGRO_REFRESH_TOKEN", ""),
        ("RECIPIENT_ID", "test-id"),
        ("PRINTER_NAME", "test-printer"),
        ("CUPS_SERVER", ""),
        ("CUPS_PORT", ""),
        ("CUPS_JOB_TIMEOUT_SECONDS", "120"),
        ("CUPS_JOB_POLL_INTERVAL_SECONDS", "2"),
        ("CUPS_PRINT_MAX_ATTEMPTS", "2"),
        ("POLL_INTERVAL", "1"),
        ("QUIET_HOURS_START", "00:00"),
        ("QUIET_HOURS_END", "00:00"),
        ("TIMEZONE", "UTC"),
        ("PRINTED_EXPIRY_DAYS", "30"),
        ("ENABLE_WEEKLY_REPORTS", "0"),
        ("ENABLE_MONTHLY_REPORTS", "0"),
        ("LOG_LEVEL", "DEBUG"),
        ("API_RATE_LIMIT_CALLS", "60"),
        ("API_RATE_LIMIT_PERIOD", "60.0"),
        ("API_RETRY_ATTEMPTS", "3"),
        ("API_RETRY_BACKOFF_INITIAL", "1.0"),
        ("API_RETRY_BACKOFF_MAX", "30.0"),
        ("SECRET_KEY", "test-secret-key"),
        ("COMMISSION_ALLEGRO", "10.0"),
        ("ALERT_EMAIL", "test@example.com"),
        ("LOW_STOCK_THRESHOLD", "5"),
        ("TIPTOP_REORDER_THRESHOLD", "5"),
        ("SMTP_SERVER", ""),
        ("SMTP_PORT", ""),
        ("SMTP_USERNAME", ""),
        ("SMTP_PASSWORD", ""),
        ("SMTP_SENDER", ""),
        ("ALLEGRO_CLIENT_ID", ""),
        ("ALLEGRO_CLIENT_SECRET", ""),
    ])

    # 1. Prevent reading from .env files by patching the loader
    from magazyn import settings_io

    def _fake_load_settings(*, include_hidden=False, example_path=settings_io.EXAMPLE_PATH, env_path=settings_io.ENV_PATH, logger=None, on_error=None):
        values = OrderedDict(test_settings)
        if not example_path.exists():
            if on_error:
                on_error(f"Settings template missing: {example_path}")
        
        if not include_hidden:
            for hidden in settings_io.HIDDEN_KEYS:
                values.pop(hidden, None)
        return values

    monkeypatch.setattr('magazyn.settings_io.load_settings', _fake_load_settings)
    # Skip creating a default user or starting background threads during app factory
    monkeypatch.setattr('magazyn.factory.create_default_user_if_needed', lambda *args, **kwargs: None)
    monkeypatch.setattr('magazyn.factory.start_print_agent', lambda *args, **kwargs: None)
    # Testy nie lacza sie z Allegro ani z Messengerem
    monkeypatch.setattr(
        'magazyn.services.offer_catalog.get_offer_details',
        lambda offer_id: {"success": False, "error": "test"},
    )
    monkeypatch.setattr('magazyn.notifications.send_messenger', lambda message: True)
    # Testy wpisuja do sesji sam login, bez konta w bazie. Prawdziwe sprawdzanie
    # sesji pokrywa test_session_invalidation.py.
    monkeypatch.setattr('magazyn.auth.login_is_current', lambda: True)
    # W kontenerze produkcyjnym DATABASE_URL wskazuje Postgres — wymusz SQLite z tmp_path
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("TESTING", "1")

    # 2. Reset the internal state of the global settings_store singleton for test isolation
    monkeypatch.setattr(settings_store, '_loaded', False)
    monkeypatch.setattr(settings_store, '_values', OrderedDict())
    monkeypatch.setattr(settings_store, '_namespace', None)

    # 3. Create the app. This will trigger the settings to be loaded via our patch.
    app = create_app({
        'TESTING': True,
        'WTF_CSRF_ENABLED': False,
        'SERVER_NAME': 'localhost',
    })

    with app.app_context():
        yield app


@pytest.fixture
def allegro_tokens():
    """Helper fixture to set Allegro OAuth tokens for a test."""

    from magazyn.env_tokens import update_allegro_tokens, clear_allegro_tokens

    def _set(access_token="test-access", refresh_token="test-refresh", expires_in=3600, metadata=None):
        update_allegro_tokens(access_token, refresh_token, expires_in, metadata)
        return access_token, refresh_token

    try:
        yield _set
    finally:
        clear_allegro_tokens()

@pytest.fixture
def client(app):
    """A test client for the app."""
    return app.test_client()

@pytest.fixture
def login(client, app):
    """Log in a test user."""
    with app.app_context():
        with client.session_transaction() as sess:
            sess["username"] = "tester"
    yield

@pytest.fixture
def app_mod(app):
    """Import magazyn.app module with the test app configured."""
    import magazyn.app as app_mod
    from magazyn.db import get_session, record_purchase, consume_stock
    from magazyn.settings_io import load_settings
    from magazyn.allegro import ALLEGRO_AUTHORIZATION_URL
    # Store the test app in the module for tests that need it
    app_mod.app = app
    # Add commonly used functions for backward compatibility in tests
    app_mod.get_session = get_session
    app_mod.record_purchase = record_purchase
    app_mod.consume_stock = consume_stock
    app_mod.load_settings = load_settings
    app_mod.ALLEGRO_AUTHORIZATION_URL = ALLEGRO_AUTHORIZATION_URL
    return app_mod


@pytest.fixture(scope="session")
def _postgres_server(tmp_path_factory):
    """Adres prawdziwego Postgresa: z TEST_POSTGRES_URL albo z pakietu pgserver."""
    url = os.environ.get("TEST_POSTGRES_URL")
    if url:
        yield url
        return
    pgserver = pytest.importorskip("pgserver", reason="brak Postgresa do testow")
    server = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    yield server.get_uri()
    server.cleanup()


@pytest.fixture
def postgres(_postgres_server, monkeypatch):
    """Pusta baza Postgres podlaczona pod ``magazyn.db`` na czas testu."""
    from sqlalchemy import create_engine, text

    import magazyn.db as db
    from magazyn.models.base import Base

    url = _postgres_server.replace("postgresql+psycopg2://", "postgresql://")
    database = url.rsplit("/", 1)[-1].split("?")[0]
    if os.environ.get("TEST_POSTGRES_URL") and "test" not in database:
        pytest.fail("Nazwa bazy w TEST_POSTGRES_URL musi zawierac 'test'")
    saved = db.engine, db.SessionLocal, db._is_postgres
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    admin.dispose()
    monkeypatch.setenv("DATABASE_URL", url)
    db.configure_engine()
    Base.metadata.create_all(db.engine)
    yield db
    db.engine.dispose()
    db.engine, db.SessionLocal, db._is_postgres = saved
