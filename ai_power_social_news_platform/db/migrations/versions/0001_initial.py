"""Initial schema: design v0.2 plus a 'trends' stage (see 0001_initial.sql).

Revision ID: 0001
Revises:
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0001_initial.sql")


def _run_raw(sql: str) -> None:
    # Through the raw psycopg cursor with no parameters: the SQL holds '%' in
    # PL/pgSQL messages and '::' casts that a bind-parameter parser would misread.
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # Login and group roles are cluster-wide and stay; drop them by hand if needed.
    _run_raw("DROP SCHEMA news CASCADE")
