"""Record external calls and model tokens for the Monitoring page (see 0012_tool_calls.sql).

Revision ID: 0012
Revises: 0011
"""

from pathlib import Path

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0012_tool_calls.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    _run_raw("SET search_path = news, public; DROP TABLE tool_calls;")
