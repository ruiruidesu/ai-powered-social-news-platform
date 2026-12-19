"""Pause the automatic Trends pull from the frontend (see 0011_trends_pause.sql).

Revision ID: 0011
Revises: 0010
"""

from pathlib import Path

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0011_trends_pause.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    _run_raw("SET search_path = news, public; ALTER TABLE desk_settings DROP COLUMN trends_paused;")
