"""Add consumption points events and request idempotency records."""

import sqlalchemy as sa
from alembic import op

revision = "0002_consumption_points"
down_revision = "0001_frozen_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "consumption_points_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("event_type", sa.String(16), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("delta_points", sa.BigInteger(), nullable=False),
        sa.Column("consumption_reference", sa.Text()),
        sa.Column("refund_reference", sa.Text()),
        sa.Column("original_credit_id", sa.Uuid()),
        sa.Column("points_record_id", sa.Uuid()),
        sa.Column("operator_account_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_consumption_points_member", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["original_credit_id"], ["consumption_points_events.id"],
            name="fk_consumption_points_original", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["points_record_id"], ["points_records.id"], name="fk_consumption_points_record", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["operator_account_id"], ["accounts.id"], name="fk_consumption_points_operator", ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount_cents > 0", name="ck_consumption_points_amount"),
        sa.CheckConstraint(
            """
            (event_type = 'credit' AND consumption_reference IS NOT NULL
             AND consumption_reference ~ '[^[:space:]]' AND refund_reference IS NULL
             AND original_credit_id IS NULL AND delta_points >= 0)
            OR
            (event_type = 'refund' AND refund_reference IS NOT NULL
             AND refund_reference ~ '[^[:space:]]' AND consumption_reference IS NULL
             AND original_credit_id IS NOT NULL AND original_credit_id <> id AND delta_points <= 0)
            """,
            name="ck_consumption_points_event_shape",
        ),
        sa.CheckConstraint("(delta_points = 0) = (points_record_id IS NULL)", name="ck_consumption_points_record_link"),
        sa.UniqueConstraint("points_record_id", name="uq_consumption_points_record"),
    )
    op.create_index(
        "uq_consumption_points_credit_reference", "consumption_points_events", ["consumption_reference"], unique=True,
        postgresql_where=sa.text("event_type = 'credit'"),
    )
    op.create_index(
        "uq_consumption_points_refund_reference", "consumption_points_events",
        ["original_credit_id", "refund_reference"], unique=True, postgresql_where=sa.text("event_type = 'refund'"),
    )
    op.create_index(
        "ix_consumption_points_member_created", "consumption_points_events",
        ["member_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.execute(
        "CREATE TRIGGER consumption_points_events_append_only "
        "BEFORE UPDATE OR DELETE OR TRUNCATE ON consumption_points_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION reject_ledger_mutation()"
    )

    op.create_table(
        "points_request_idempotencies",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("actor_account_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(128, collation="C"), nullable=False),
        sa.Column("request_fingerprint", sa.LargeBinary(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_account_id"], ["accounts.id"], name="fk_points_request_actor", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["event_id"], ["consumption_points_events.id"], name="fk_points_request_event", ondelete="RESTRICT",
        ),
        sa.CheckConstraint("operation IN ('credit', 'refund')", name="ck_points_request_operation"),
        sa.CheckConstraint(
            """idempotency_key COLLATE "C" ~ '^[A-Za-z0-9._:-]+$'""", name="ck_points_request_key_format",
        ),
        sa.CheckConstraint("octet_length(request_fingerprint) = 32", name="ck_points_request_fingerprint_size"),
        sa.UniqueConstraint("operation", "actor_account_id", "idempotency_key", name="uq_points_request_scope"),
    )


def downgrade() -> None:
    op.drop_table("points_request_idempotencies")
    op.drop_table("consumption_points_events")
