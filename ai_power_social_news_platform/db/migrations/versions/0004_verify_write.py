"""Verify and write in the Desk (see 0004_verify_write.sql).

Revision ID: 0004
Revises: 0003
"""

from pathlib import Path

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0004_verify_write.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # The 'edit_script' enum value stays (PostgreSQL cannot drop enum values). set_story_status
    # keeps its multi-role form: with one row per move it behaves exactly as before.
    _run_raw("""
        SET search_path = news, public;
        DELETE FROM artifacts WHERE kind = 'edit_script';
        ALTER TABLE evidence DROP COLUMN source_check;
        DELETE FROM story_transitions WHERE actor_role = 'reviewer' AND to_status = 'writing'
           AND from_status IN ('awaiting_selection', 'verifying', 'verified');
        ALTER TABLE story_transitions DROP CONSTRAINT story_transitions_pkey;
        ALTER TABLE story_transitions ADD PRIMARY KEY (from_status, to_status);
        DELETE FROM editorial_decisions WHERE kind IN ('skip_verification', 'continue_writing', 'retry_verification');
        ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
        ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
          'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve',
          'request_changes', 'abandon'));
    """)
