"""Time and timeouts of external calls (see 0013_tool_call_time.sql).

Revision ID: 0013
Revises: 0012
"""

from pathlib import Path

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0013_tool_call_time.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    _run_raw("SET search_path = news, public; DROP INDEX tool_calls_run; ALTER TABLE tool_calls DROP COLUMN duration_ms, DROP COLUMN timed_out;")
