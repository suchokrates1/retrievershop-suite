"""Migracje Alembica na Postgresie: od zera i na danych sprzed zmiany."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from magazyn.models.base import Base

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def alembic_config(postgres):
    with postgres.engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    # Bez pliku ini: env.py nie przestawia wtedy logowania calego procesu.
    config = Config()
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    return config


def test_migracje_od_zera_daja_tabele_z_modeli(postgres, alembic_config):
    command.upgrade(alembic_config, "head")
    inspector = inspect(postgres.engine)
    missing = {
        f"{table.name}.{column.name}"
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if not inspector.has_table(table.name)
        or column.name not in {c["name"] for c in inspector.get_columns(table.name)}
    }
    assert missing == set()


def test_stare_korekty_trafiaja_do_rejestru(postgres, alembic_config):
    """Zly rodzaj znaczylby druga korekte do tego samego zwrotu albo jej brak."""
    command.upgrade(alembic_config, "f0a9e57a7e01")
    orders = {  # zamowienie: (zmieniany wariant, status, zwrot, rozliczony)
        "zwrot": (False, "zwrot", "completed", True),
        "nieodebrane": (False, "zwrot", "not_collected", False),
        "anulowane": (False, "anulowano", None, None),
        "wariant": (True, "dostarczono", None, None),
        "wariant-otwarty-zwrot": (True, "zwrot", "delivered", False),
        "wariant-i-zwrot": (True, "zwrot", "completed", True),
    }
    with postgres.engine.begin() as conn:
        for number, (order_id, (edited, status, ret, refunded)) in enumerate(orders.items()):
            conn.execute(text(
                "INSERT INTO orders (order_id, wfirma_invoice_id, wfirma_correction_id,"
                " wfirma_correction_number, items_locally_edited, real_profit_is_final,"
                " real_profit_fee_source) VALUES (:id, 1, :kor, 'K', :edited, TRUE, 'api')"
            ), {"id": f"allegro_{order_id}", "kor": 100 + number, "edited": edited})
            conn.execute(text(
                "INSERT INTO order_status_logs (order_id, status) VALUES (:id, :status)"
            ), {"id": f"allegro_{order_id}", "status": status})
            if ret:
                conn.execute(text(
                    "INSERT INTO returns (order_id, status, refund_processed, stock_restored,"
                    " messenger_notified) VALUES (:id, :status, :refunded, FALSE, FALSE)"
                ), {"id": f"allegro_{order_id}", "status": ret, "refunded": refunded})

    command.upgrade(alembic_config, "head")
    with postgres.engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT substr(order_id, 9) AS name, kind, return_id IS NOT NULL AS linked,"
            " wfirma_id, emailed_at IS NOT NULL AS sent FROM invoice_corrections"
        )).all()
        final = conn.scalar(text("SELECT count(*) FROM orders WHERE real_profit_is_final"))
    assert {row.name: (row.kind, row.linked) for row in rows} == {
        "zwrot": ("return", True),
        "nieodebrane": ("full", False),
        "anulowane": ("full", False),
        "wariant": ("variant", False),
        "wariant-otwarty-zwrot": ("variant", False),
        "wariant-i-zwrot": ("full", False),
    }
    assert len(rows) == 6 and all(row.wfirma_id and row.sent for row in rows)
    assert final == 0
