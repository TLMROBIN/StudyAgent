"""Add optional AI consent and short-lived question profile feedback."""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0035_qp"
down_revision = "20261227_0034_qp"
branch_labels = None
depends_on = None

PREFERENCES = "question_profile_preferences"
FEEDBACK = "question_profile_feedback"


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if inspector is None or "ai_enabled" not in {col["name"] for col in inspector.get_columns(PREFERENCES)}:
        op.add_column(PREFERENCES, sa.Column("ai_enabled", sa.Boolean, nullable=False, server_default=sa.false()))
    if inspector is None or not inspector.has_table(FEEDBACK):
        op.create_table(
            FEEDBACK,
            sa.Column("observation_id", sa.String(64), primary_key=True),
            sa.Column("student_id", sa.Integer, sa.ForeignKey(f"{PREFERENCES}.student_id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("subject", sa.String(16), nullable=False),
            sa.Column("rating", sa.String(10), nullable=True),
            sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("rating IN ('accurate', 'inaccurate')", name="ck_qp_feedback_rating"),
        )
        op.create_index("ix_question_profile_feedback_student_id", FEEDBACK, ["student_id"])
        op.create_index("ix_question_profile_feedback_expires_at", FEEDBACK, ["expires_at"])


def downgrade() -> None:
    # Old code must never resume recording under an acknowledgment it did not present.
    op.execute(sa.text(
        "UPDATE question_profile_preferences SET record_enabled = false, notice_version = NULL, "
        "record_since = NULL, generation = generation + 1, revision = revision + 1, last_mutation = NULL "
        "WHERE notice_version = 'question-profile-trial-v2'"
    ))
    if op.get_context().dialect.name == "sqlite":
        op.execute(sa.text(
            "UPDATE system_configs SET value = CASE WHEN json_extract(value, '$.all_students') = 1 "
            "THEN json_set(json_remove(value, '$.all_students'), '$.enabled', json('false'), "
            "'$.revision', json_extract(value, '$.revision') + 1) "
            "ELSE json_remove(value, '$.all_students') END "
            "WHERE key = 'question_profile_pilot' AND json_valid(value)"
        ))
    op.drop_table(FEEDBACK)
    with op.batch_alter_table(PREFERENCES) as batch:
        batch.drop_column("ai_enabled")
