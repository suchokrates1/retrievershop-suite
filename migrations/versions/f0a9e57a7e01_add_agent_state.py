"""Tabela agent_state w Alembic (dotad tworzyl ja agent druku).

Revision ID: f0a9e57a7e01
Revises: a8b9c0d1e2f3
"""

from alembic import op

revision = "f0a9e57a7e01"
down_revision = "a8b9c0d1e2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE IF NOT EXISTS agent_state(key TEXT PRIMARY KEY, value TEXT)")


def downgrade() -> None:
    # Tabele tworzy tez agent druku i trzyma w niej stan przesylek, wiec zostaje.
    pass
