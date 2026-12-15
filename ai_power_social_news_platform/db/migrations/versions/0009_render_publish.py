"""The video step (Dreamina) and publishing run as jobs (see 0009_render_publish.sql).

Revision ID: 0009
Revises: 0008
"""

from pathlib import Path

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0009_render_publish.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    _run_raw("""
        SET search_path = news, public;
        ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
        DELETE FROM editorial_decisions WHERE kind = 'render_again';
        ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
          'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
          'abandon', 'skip_verification', 'continue_writing', 'retry_verification', 'start_creation',
          'back_to_script', 'select_asset', 'unselect_asset', 'capture_page'));
        DELETE FROM story_transitions WHERE from_status = 'in_review' AND to_status = 'rendering';
        ALTER TABLE stage_runs DROP COLUMN progress;
    """)
