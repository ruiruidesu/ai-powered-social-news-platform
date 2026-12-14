"""Collect v2: expand jobs, post score and flags (see 0003_collect_v2.sql).

Revision ID: 0003
Revises: 0002
"""

from pathlib import Path

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0003_collect_v2.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # The 'expand' enum value stays (PostgreSQL cannot drop enum values); delete its runs first.
    _run_raw("""
        DELETE FROM news.stage_runs WHERE stage = 'expand';
        ALTER TABLE news.stage_runs DROP COLUMN params;
        ALTER TABLE news.story_posts DROP COLUMN source, DROP COLUMN score, DROP COLUMN flags;
        ALTER TABLE news.collections DROP COLUMN referenced;
    """)
