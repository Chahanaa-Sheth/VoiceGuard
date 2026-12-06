"""database-level call lifecycle guard

A terminal call (completed/failed) can never go back to in_progress or change to
the other terminal status, and ended_at / started_at never change once set. The
application already behaves this way; the trigger makes it hold even for direct
SQL, bugs, or future code paths.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION calls_guard_lifecycle() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status <> 'in_progress' AND NEW.status IS DISTINCT FROM OLD.status THEN
                RAISE EXCEPTION 'terminal call status is immutable'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF OLD.ended_at IS NOT NULL AND NEW.ended_at IS DISTINCT FROM OLD.ended_at THEN
                RAISE EXCEPTION 'call ended_at is immutable once set'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            IF OLD.started_at IS NOT NULL AND NEW.started_at IS DISTINCT FROM OLD.started_at THEN
                RAISE EXCEPTION 'call started_at is immutable once set'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_calls_guard_lifecycle
        BEFORE UPDATE ON calls
        FOR EACH ROW EXECUTE FUNCTION calls_guard_lifecycle()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_calls_guard_lifecycle ON calls")
    op.execute("DROP FUNCTION calls_guard_lifecycle()")
