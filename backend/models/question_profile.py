from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.models.base import TimestampMixin


class QuestionProfilePreference(TimestampMixin, Base):
    __tablename__ = "question_profile_preferences"

    student_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    record_enabled: Mapped[bool] = mapped_column(default=False, server_default="0")
    ai_enabled: Mapped[bool] = mapped_column(default=False, server_default="0")
    generation: Mapped[int] = mapped_column(default=0, server_default="0")
    revision: Mapped[int] = mapped_column(default=0, server_default="0")
    record_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notice_version: Mapped[str | None] = mapped_column(String(32))
    subject_cutoffs: Mapped[dict] = mapped_column(JSON, default=dict)
    last_mutation: Mapped[str | None] = mapped_column(String(32))


class QuestionProfileEvidence(TimestampMixin, Base):
    __tablename__ = "question_profile_evidence"
    __table_args__ = (
        Index("ix_qp_student_subject_source", "student_id", "subject", "source_at", "id"),
        Index("ix_qp_student_subject_problem", "student_id", "subject", "problem_key", "source_at"),
        Index("ix_qp_job_next", "state", "next_attempt_at", "id"),
        Index("ix_qp_job_lease", "state", "lease_until"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    user_message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), unique=True)
    assistant_message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    prior_hint_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), index=True)
    subject: Mapped[str] = mapped_column(String(16))
    classroom_id_at_capture: Mapped[int | None] = mapped_column(ForeignKey("classrooms.id", ondelete="SET NULL"))
    generation: Mapped[int]
    config_revision: Mapped[int]
    source_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    problem_key: Mapped[str | None] = mapped_column(String(64))
    problem_identity_kind: Mapped[str] = mapped_column(String(24), default="unconfirmed")
    origin_ref: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    origin_assistant_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), index=True)
    image_anchor: Mapped[bool] = mapped_column(default=False, server_default="0")
    state: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(32))
    schema_version: Mapped[int]
    extractor_version: Mapped[str] = mapped_column(String(32))
    rulebook_version: Mapped[str] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(default=1, server_default="1")
    evidence_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    correction_code: Mapped[str | None] = mapped_column(String(24))


class QuestionProfileFeedback(Base):
    __tablename__ = "question_profile_feedback"
    __table_args__ = (CheckConstraint("rating IN ('accurate', 'inaccurate')", name="ck_qp_feedback_rating"),)

    observation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    student_id: Mapped[int] = mapped_column(
        ForeignKey("question_profile_preferences.student_id", ondelete="CASCADE"), index=True,
    )
    subject: Mapped[str] = mapped_column(String(16))
    rating: Mapped[str | None] = mapped_column(String(10))
    revision: Mapped[int] = mapped_column(default=1, server_default="1")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
