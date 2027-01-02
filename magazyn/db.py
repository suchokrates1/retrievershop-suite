import os
from contextlib import contextmanager
import logging
from pathlib import Path
import secrets
import sqlite3
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from werkzeug.security import generate_password_hash

from .models.base import Base
from .models.registry import import_all_models
from .models.users import User
from .config import settings
from .notifications import send_stock_alert

TWOPLACES = Decimal("0.01")

logger = logging.getLogger(__name__)

import_all_models()

from . import session_hooks  # noqa: E402,F401  rejestruje zdarzenia sesji


def to_decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value.quantize(TWOPLACES, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)

engine = None
SessionLocal = None
_is_postgres = False


MIGRATIONS_DIR = Path(__file__).with_name("migrations")

SQLITE_CONNECT_ARGS = {"check_same_thread": False, "timeout": 5}
# WAL mode - wymaga montowania katalogu (nie pojedynczego pliku) w Docker
SQLITE_JOURNAL_MODE = "WAL"
SQLITE_BUSY_TIMEOUT_MS = 30000


def is_postgres() -> bool:
    """Zwraca True jesli silnik to PostgreSQL."""
    return _is_postgres


def _configure_sqlite_connection(dbapi_connection):
    """Apply common SQLite PRAGMA settings to the given connection."""

    cursor = dbapi_connection.cursor()
    try:
        try:
            cursor.execute(f"PRAGMA journal_mode={SQLITE_JOURNAL_MODE}")
        except sqlite3.OperationalError as exc:
            logger.warning(
                "Unable to set SQLite journal_mode to %s; continuing without WAL mode: %s",
                SQLITE_JOURNAL_MODE,
                exc,
            )
        else:
            # ``journal_mode`` returns the active mode as a row, consume it to avoid
            # leaving the cursor in a pending state.
            try:
                cursor.fetchone()
            except sqlite3.Error:  # pragma: no cover - defensive
                pass

        try:
            cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        except sqlite3.OperationalError as exc:
            logger.warning(
                "Unable to set SQLite busy_timeout; continuing with default timeout: %s",
                exc,
            )

        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        except sqlite3.OperationalError as exc:
            logger.warning(
                "Unable to enable SQLite foreign_keys; continuing without enforcement: %s",
                exc,
            )
    finally:
        cursor.close()


def sqlite_connect(db_path=None, *, apply_pragmas=True, **kwargs):
    """Return a SQLite connection with standard settings applied.

    UWAGA: Uzywaj tylko do operacji specyficznych dla SQLite
    (np. skrypty migracji). Do zapytan runtime uzywaj ``db_connect()``.
    """

    if db_path is None:
        if engine is None:
            raise RuntimeError(
                "Database not configured. Call configure_engine() first."
            )
        db_path = engine.url.database

    params = {**SQLITE_CONNECT_ARGS, **kwargs}
    conn = sqlite3.connect(str(db_path), **params)
    if apply_pragmas:
        _configure_sqlite_connection(conn)
    return conn


@contextmanager
def db_connect():
    """Context manager dla raw SQL przez SQLAlchemy Connection.

    Dziala na obu backendach (SQLite i PostgreSQL).
    Uzywa ``text()`` do zapytan z ``:named`` parametrami.

    Przyklad::

        with db_connect() as conn:
            conn.execute(text("INSERT INTO t(k) VALUES (:v)"), {"v": 1})
    """
    if engine is None:
        raise RuntimeError("Database not configured. Call configure_engine() first.")
    with engine.connect() as conn:
        yield conn
        conn.commit()


def table_has_column(table_name: str, column_name: str) -> bool:
    """Sprawdza czy tabela ma kolumne. Dziala na SQLite i PostgreSQL."""
    with engine.connect() as conn:
        if _is_postgres:
            row = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = :tbl AND column_name = :col"
                ),
                {"tbl": table_name, "col": column_name},
            ).fetchone()
            return row is not None
        else:
            rows = conn.execute(
                text(f"PRAGMA table_info({table_name})")
            ).fetchall()
            return column_name in [r[1] for r in rows]


def configure_engine(db_path=None):
    """Create SQLAlchemy engine and session factory.

    Jesli zmienna DATABASE_URL jest ustawiona, laczy sie z PostgreSQL.
    W przeciwnym razie uzywa SQLite pod sciezka ``db_path``.
    """
    global engine, SessionLocal, _is_postgres

    database_url = os.environ.get("DATABASE_URL", "")

    if database_url.startswith("postgresql"):
        _is_postgres = True
        logger.info("Configuring engine for PostgreSQL")
        engine = create_engine(
            database_url,
            future=True,
            pool_size=5,
            max_overflow=10,
            pool_pre_ping=True,
        )
    else:
        _is_postgres = False
        if db_path is None:
            raise ValueError("db_path is required when DATABASE_URL is not set")
        logger.info("Configuring engine for %s", db_path)
        engine = create_engine(
            f"sqlite:///{db_path}",
            future=True,
            connect_args=SQLITE_CONNECT_ARGS,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _record):
            _configure_sqlite_connection(dbapi_connection)

    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    logger.debug("SessionLocal set to: %s", SessionLocal)


@contextmanager
def get_session():
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception as e:
        session.rollback()
        logger.exception("Database session error: %s", e)
        raise
    finally:
        session.close()


def init_db():
    """Initialize the SQLite database and create required tables."""
    Base.metadata.create_all(engine)

def reset_db(*, force: bool = False):
    """Drop all tables and recreate them.

    Bezpiecznik: na PostgreSQL wymaga JAWNEGO ``force=True`` przekazanego przez
    kod wywolujacy. Zmienna srodowiskowa TESTING=1 (ani PYTEST_CURRENT_TEST) NIE
    wystarcza - mogla by zostac przypadkowo ustawiona w kontenerze produkcyjnym
    (np. przy recznym debugowaniu) i sama w sobie nie moze odblokowac DROP ALL
    na prod. Testy jednostkowe usuwaja DATABASE_URL i uzywaja izolowanego
    SQLite (patrz magazyn/tests/conftest.py), wiec ten warunek ich nie dotyczy.
    """
    database_url = os.environ.get("DATABASE_URL", "")
    if database_url.startswith("postgresql") and not force:
        raise RuntimeError(
            "reset_db() blocked on PostgreSQL. Unset DATABASE_URL for isolated tests "
            "or pass force=True explicitly only in controlled, trusted code paths."
        )
    from sqlalchemy import text
    Base.metadata.drop_all(engine)
    if _is_postgres:
        with engine.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
            conn.commit()
    else:
        with sqlite_connect() as conn:
            conn.execute("DROP TABLE IF EXISTS alembic_version")
            conn.commit()
    Base.metadata.create_all(engine)


def create_default_user_if_needed(app):
    """Ensure the default admin account exists."""
    with app.app_context():
        with get_session() as session:
            try:
                user = session.query(User).filter_by(username="kontakt@retrievershop.pl").first()
            except Exception:
                # If schema is missing (e.g., test DB reconfigured), rebuild and retry
                session.rollback()
                init_db()
                user = session.query(User).filter_by(username="kontakt@retrievershop.pl").first()

            if not user:
                # Migracja ze starego loginu "admin" jesli istnieje
                old_user = session.query(User).filter_by(username="admin").first()
                if old_user:
                    # Tylko zmiana loginu; haslo uzytkownika zostaje jego.
                    old_user.username = "kontakt@retrievershop.pl"
                else:
                    # Haslo nigdy nie moze byc wpisane w kodzie (publiczne repo).
                    password = os.environ.get("ADMIN_PASSWORD")
                    if not password:
                        password = secrets.token_urlsafe(24)
                        logger.warning(
                            "Utworzono konto administratora z losowym haslem - ustaw "
                            "wlasne: python -m magazyn.set_password"
                        )
                    session.add(
                        User(
                            username="kontakt@retrievershop.pl",
                            password=generate_password_hash(password, salt_length=16),
                        )
                    )


def record_purchase(
    product_id,
    size,
    quantity,
    price,
    purchase_date=None,
    barcode=None,
    invoice_number=None,
    supplier=None,
    notes=None,
    session=None,
):
    """Insert a purchase batch and increase stock quantity.
    
    Args:
        product_id: Product ID
        size: Product size
        quantity: Number of units purchased
        price: Purchase price per unit
        purchase_date: Date of purchase (defaults to now)
        barcode: EAN code from invoice
        invoice_number: Invoice/receipt number
        supplier: Supplier name
        notes: Additional notes
    """
    from .services.stock_records import record_purchase as _record_purchase

    return _record_purchase(
        product_id,
        size,
        quantity,
        price,
        session_factory=get_session,
        decimal_converter=to_decimal,
        purchase_date=purchase_date,
        barcode=barcode,
        invoice_number=invoice_number,
        supplier=supplier,
        notes=notes,
        session=session,
    )


def record_sale(
    session,
    product_id,
    size,
    quantity,
    purchase_cost=Decimal("0.00"),
    sale_price=Decimal("0.00"),
    shipping_cost=Decimal("0.00"),
    commission_fee=Decimal("0.00"),
    sale_date=None,
    order_id=None,
):
    """Record a sale inside an existing session."""
    from .services.stock_records import record_sale as _record_sale

    return _record_sale(
        session,
        product_id,
        size,
        quantity,
        decimal_converter=to_decimal,
        purchase_cost=purchase_cost,
        sale_price=sale_price,
        shipping_cost=shipping_cost,
        commission_fee=commission_fee,
        sale_date=sale_date,
        order_id=order_id,
    )


def consume_stock(
    product_id,
    size,
    quantity,
    sale_price=Decimal("0.00"),
    shipping_cost=Decimal("0.00"),
    commission_fee=Decimal("0.00"),
    order_id=None,
    session=None,
):
    """Remove quantity from stock and record the sale.

    Wycena metoda sredniej wazonej (AVCO) - koszt zakupu = proporcjonalny
    udzial ``ProductSize.stock_value`` (patrz services/stock_records.py).
    """
    from .services.stock_records import consume_stock as _consume_stock

    return _consume_stock(
        product_id,
        size,
        quantity,
        session_factory=get_session,
        decimal_converter=to_decimal,
        twoplaces=TWOPLACES,
        low_stock_threshold=settings.LOW_STOCK_THRESHOLD,
        order_id=order_id,
        stock_alert_sender=send_stock_alert,
        log=logger,
        sale_price=sale_price,
        shipping_cost=shipping_cost,
        commission_fee=commission_fee,
        session=session,
    )
