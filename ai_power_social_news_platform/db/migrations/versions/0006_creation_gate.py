"""The editor confirms the script before creation starts (see 0006_creation_gate.sql).

Revision ID: 0006
Revises: 0005
"""

from pathlib import Path

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

SQL = Path(__file__).with_name("0006_creation_gate.sql")


def _run_raw(sql: str) -> None:
    raw = op.get_bind().connection.dbapi_connection
    with raw.cursor() as cur:
        cur.execute(sql)


def upgrade() -> None:
    _run_raw(SQL.read_text(encoding="utf-8"))


def downgrade() -> None:
    # Stories waiting at the gate go back to review, as the old flow had them.
    _run_raw("""
        SET search_path = news, public;
        WITH moved AS (UPDATE stories SET status = 'in_review', updated_at = now()
                        WHERE status IN ('written', 'rendering') RETURNING id, status)
        INSERT INTO story_events (story_id, from_status, to_status, actor, note)
        SELECT id, 'written', 'in_review', 'migration', 'script review step removed' FROM moved;
        DELETE FROM story_transitions WHERE actor_role = 'reviewer' AND (from_status, to_status) IN (
          ('written', 'rendering'), ('written', 'changes_requested'), ('rendering', 'written'),
          ('rendering', 'abandoned'));
        DELETE FROM editorial_decisions WHERE kind IN ('start_creation', 'back_to_script');
        ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
        ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
          'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve',
          'request_changes', 'abandon', 'skip_verification', 'continue_writing', 'retry_verification'));
    """)
