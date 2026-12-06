"""calls and conversation_events

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "calls",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("external_call_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("ended_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), server_default="in_progress", nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calls")),
        sa.UniqueConstraint("source", "external_call_id", name=op.f("uq_calls_source_external_call_id")),
        sa.CheckConstraint("status IN ('in_progress', 'completed', 'failed')", name=op.f("ck_calls_status_valid")),
        sa.CheckConstraint(
            "started_at IS NULL OR ended_at IS NULL OR ended_at >= started_at",
            name=op.f("ck_calls_ended_after_started"),
        ),
        sa.CheckConstraint(
            "(status = 'in_progress') = (ended_at IS NULL)",
            name=op.f("ck_calls_terminal_status_has_end"),
        ),
    )
    op.create_table(
        "conversation_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("call_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("speaker", sa.Text(), nullable=True),
        sa.Column("occurred_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("received_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.CHAR(64), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversation_events")),
        sa.ForeignKeyConstraint(
            ["call_id"], ["calls.id"], name=op.f("fk_conversation_events_call_id_calls"), ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("call_id", "event_id", name=op.f("uq_conversation_events_call_id_event_id")),
        sa.UniqueConstraint("call_id", "sequence", name=op.f("uq_conversation_events_call_id_sequence")),
        sa.UniqueConstraint("call_id", "idempotency_key", name=op.f("uq_conversation_events_call_id_idempotency_key")),
        sa.CheckConstraint("sequence >= 0", name=op.f("ck_conversation_events_sequence_non_negative")),
        sa.CheckConstraint(
            "event_type IN ('call_started', 'utterance', 'tool_call', 'call_ended', 'call_failed')",
            name=op.f("ck_conversation_events_event_type_valid"),
        ),
        sa.CheckConstraint(
            "speaker IS NULL OR speaker IN ('agent', 'customer', 'system')",
            name=op.f("ck_conversation_events_speaker_valid"),
        ),
        sa.CheckConstraint("jsonb_typeof(payload) = 'object'", name=op.f("ck_conversation_events_payload_is_object")),
        sa.CheckConstraint("char_length(payload_hash) = 64", name=op.f("ck_conversation_events_payload_hash_length")),
    )
    # Events are append-only: reject UPDATE and DELETE at the database level.
    op.execute(
        """
        CREATE FUNCTION conversation_events_forbid_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'conversation_events is append-only'
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_conversation_events_append_only
        BEFORE UPDATE OR DELETE ON conversation_events
        FOR EACH ROW EXECUTE FUNCTION conversation_events_forbid_mutation()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_conversation_events_append_only ON conversation_events")
    op.execute("DROP FUNCTION conversation_events_forbid_mutation()")
    op.drop_table("conversation_events")
    op.drop_table("calls")
