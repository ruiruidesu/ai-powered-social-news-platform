"""The editor picks the assets; no quote cards; failed assets can be filled (see 0008_asset_choice.sql).

Revision ID: 0008
Revises: 0007
"""

from pathlib import Path

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0008_asset_choice.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # Deleted quote cards are not restored.
    _run_raw("""
        SET search_path = news, public;
        ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
        DELETE FROM editorial_decisions WHERE kind IN ('select_asset', 'unselect_asset', 'capture_page');
        ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
          'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
          'abandon', 'skip_verification', 'continue_writing', 'retry_verification', 'start_creation',
          'back_to_script'));
        ALTER TABLE assets DROP CONSTRAINT assets_kind_check;
        ALTER TABLE assets ADD CONSTRAINT assets_kind_check CHECK (kind IN ('x_photo', 'x_video', 'x_gif',
          'x_post_card', 'page_shot', 'page_quote', 'quote_card', 'upload'));
        REVOKE UPDATE (status, error, path, mime, bytes, sha256, width, height, duration_ms, description,
                       created_by, created_at, selected, selected_by, selected_at) ON assets FROM news_reviewer;
        ALTER TABLE assets DROP COLUMN selected, DROP COLUMN selected_by, DROP COLUMN selected_at,
                           DROP COLUMN review;
    """)
