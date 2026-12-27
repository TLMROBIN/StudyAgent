"""Add optional self-only question evidence and consent."""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0034_qp"
down_revision = "20261221_0032"
branch_labels = None
depends_on = None

PREFERENCES = "question_profile_preferences"
EVIDENCE = "question_profile_evidence"
INDEXES = (
    ("ix_qp_student_subject_source", ["student_id", "subject", "source_at", "id"]),
    ("ix_qp_student_subject_problem", ["student_id", "subject", "problem_key", "source_at"]),
    ("ix_qp_job_next", ["state", "next_attempt_at", "id"]),
    ("ix_qp_job_lease", ["state", "lease_until"]),
    ("ix_question_profile_evidence_conversation_id", ["conversation_id"]),
    ("ix_question_profile_evidence_prior_hint_message_id", ["prior_hint_message_id"]),
    ("ix_question_profile_evidence_expires_at", ["expires_at"]),
    ("ix_question_profile_evidence_origin_assistant_message_id", ["origin_assistant_message_id"]),
)


def timestamps():
    return [
        sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names()) if not op.get_context().as_sql else set()
    if PREFERENCES not in tables:
        op.create_table(
            PREFERENCES,
            sa.Column("student_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("record_enabled", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("generation", sa.Integer, nullable=False, server_default="0"),
            sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
            sa.Column("record_since", sa.DateTime(timezone=True)),
            sa.Column("notice_version", sa.String(32)),
            sa.Column("subject_cutoffs", sa.JSON, nullable=False),
            sa.Column("last_mutation", sa.String(32)),
            *timestamps(),
        )
    if EVIDENCE not in tables:
        op.create_table(
            EVIDENCE,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("student_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("conversation_id", sa.Integer, sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("assistant_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
            sa.Column("prior_hint_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="CASCADE")),
            sa.Column("subject", sa.String(16), nullable=False),
            sa.Column("classroom_id_at_capture", sa.Integer, sa.ForeignKey("classrooms.id", ondelete="SET NULL")),
            sa.Column("generation", sa.Integer, nullable=False),
            sa.Column("config_revision", sa.Integer, nullable=False),
            sa.Column("source_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("problem_key", sa.String(64)),
            sa.Column("problem_identity_kind", sa.String(24), nullable=False),
            sa.Column("origin_ref", sa.JSON),
            sa.Column("origin_assistant_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="CASCADE")),
            sa.Column("image_anchor", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("state", sa.String(16), nullable=False),
            sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
            sa.Column("lease_until", sa.DateTime(timezone=True)),
            sa.Column("lease_token", sa.String(32)),
            sa.Column("schema_version", sa.Integer, nullable=False),
            sa.Column("extractor_version", sa.String(32), nullable=False),
            sa.Column("rulebook_version", sa.String(32), nullable=False),
            sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
            sa.Column("evidence_json", sa.JSON),
            sa.Column("correction_code", sa.String(24)),
            *timestamps(),
            sqlite_autoincrement=True,
        )
        for name, columns in INDEXES:
            op.create_index(name, EVIDENCE, columns)


def downgrade() -> None:
    op.execute("DELETE FROM system_configs WHERE key = 'question_profile_pilot'")
    op.drop_table(EVIDENCE)
    op.drop_table(PREFERENCES)
