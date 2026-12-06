"""evaluations and findings (append-only audit records)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
TS = postgresql.TIMESTAMP(timezone=True)


def upgrade() -> None:
    op.create_table(
        "evaluations",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("call_id", UUID, nullable=False),
        sa.Column("input_hash", sa.CHAR(64), nullable=False),
        sa.Column("policy_version", sa.Text(), nullable=False),
        sa.Column("call_status", sa.Text(), nullable=False),
        sa.Column("event_count", sa.Integer(), nullable=False),
        sa.Column("last_sequence", sa.Integer(), nullable=True),
        sa.Column("evaluated_at", TS, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluations")),
        sa.ForeignKeyConstraint(["call_id"], ["calls.id"], name=op.f("fk_evaluations_call_id_calls"), ondelete="RESTRICT"),
        sa.UniqueConstraint("call_id", "input_hash", name=op.f("uq_evaluations_call_id_input_hash")),
        sa.CheckConstraint("event_count >= 0", name=op.f("ck_evaluations_event_count_non_negative")),
    )
    op.create_table(
        "findings",
        sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("call_id", UUID, nullable=False),
        sa.Column("evaluation_id", UUID, nullable=False),
        sa.Column("policy_id", sa.Text(), nullable=False),
        sa.Column("policy_version", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("evidence_event_ids", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("fingerprint", sa.CHAR(64), nullable=False),
        sa.Column("created_at", TS, server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_findings")),
        sa.ForeignKeyConstraint(["call_id"], ["calls.id"], name=op.f("fk_findings_call_id_calls"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["evaluation_id"], ["evaluations.id"], name=op.f("fk_findings_evaluation_id_evaluations"), ondelete="RESTRICT"),
        sa.UniqueConstraint("call_id", "fingerprint", name=op.f("uq_findings_call_id_fingerprint")),
        sa.CheckConstraint("severity IN ('info', 'low', 'medium', 'high', 'critical')", name=op.f("ck_findings_severity_valid")),
        sa.CheckConstraint(
            "outcome IN ('violation', 'compliant', 'signal', 'needs_review', 'pending')",
            name=op.f("ck_findings_outcome_valid"),
        ),
    )
    op.create_table(
        "evaluation_findings",
        sa.Column("evaluation_id", UUID, nullable=False),
        sa.Column("finding_id", UUID, nullable=False),
        sa.PrimaryKeyConstraint("evaluation_id", "finding_id", name=op.f("pk_evaluation_findings")),
        sa.ForeignKeyConstraint(["evaluation_id"], ["evaluations.id"], name=op.f("fk_evaluation_findings_evaluation_id_evaluations"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["finding_id"], ["findings.id"], name=op.f("fk_evaluation_findings_finding_id_findings"), ondelete="RESTRICT"),
    )
    op.execute(
        """
        CREATE FUNCTION audit_records_forbid_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit records are append-only'
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$
        """
    )
    for table in ("evaluations", "findings", "evaluation_findings"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION audit_records_forbid_mutation()"
        )


def downgrade() -> None:
    for table in ("evaluation_findings", "findings", "evaluations"):
        op.execute(f"DROP TRIGGER trg_{table}_append_only ON {table}")
    op.execute("DROP FUNCTION audit_records_forbid_mutation()")
    op.drop_table("evaluation_findings")
    op.drop_table("findings")
    op.drop_table("evaluations")
