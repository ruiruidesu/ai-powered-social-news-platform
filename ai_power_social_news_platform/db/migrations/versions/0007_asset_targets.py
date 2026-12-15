"""Assets from the start, asset targets, two schema fixes (see 0007_asset_targets.sql).

Revision ID: 0007
Revises: 0006
"""

from pathlib import Path

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0007_asset_targets.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # The 'assets' stage value stays (PostgreSQL cannot drop an enum value); its runs are removed.
    # The attempt key is not restored: stories that ran a stage twice would violate it.
    _run_raw("""
        SET search_path = news, public;
        ALTER TABLE assets DROP COLUMN target_id;
        DROP TABLE asset_targets;
        DELETE FROM stage_runs WHERE stage::text = 'assets';
    """)
