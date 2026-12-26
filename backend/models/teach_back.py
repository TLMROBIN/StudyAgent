"""Private explanation history and durable generation bookkeeping."""

from sqlalchemy import ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.models.base import TimestampMixin


class TeachBackState(TimestampMixin, Base):
    __tablename__ = "chat_teach_back_state"

    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[int] = mapped_column(default=0)
    mode: Mapped[str] = mapped_column(String(16), default="ordinary")
    episode_id: Mapped[str | None] = mapped_column(String(32))
    anchor_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    task_start_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    target: Mapped[str | None] = mapped_column(String(12))
    context_digest: Mapped[str | None] = mapped_column(String(64))
    pending_attempt_id: Mapped[int | None] = mapped_column(ForeignKey("chat_request_attempts.id", ondelete="SET NULL"))
    probe_count: Mapped[int] = mapped_column(default=0)


class TeachBackTurn(TimestampMixin, Base):
    __tablename__ = "chat_teach_back_turn"
    __table_args__ = (
        Index("ix_chat_teach_back_turn_history", "conversation_id", "episode_id", "attempt_id"),
    )

    attempt_id: Mapped[int] = mapped_column(ForeignKey("chat_request_attempts.id", ondelete="CASCADE"), primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    episode_id: Mapped[str] = mapped_column(String(32))
    anchor_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    target: Mapped[str] = mapped_column(String(12))
    context_digest: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[str] = mapped_column(String(64))
    student_text: Mapped[str | None] = mapped_column(Text)
    input_version: Mapped[int]
    phase: Mapped[str] = mapped_column(String(16), default="accepted")
    payload_model: Mapped[dict] = mapped_column(JSON)
    reservation_json: Mapped[dict | None] = mapped_column(JSON)
    settlement_json: Mapped[dict | None] = mapped_column(JSON)
    public_reply: Mapped[str | None] = mapped_column(Text)
    result_action: Mapped[str | None] = mapped_column(String(24))
    result_gap: Mapped[str | None] = mapped_column(String(24))
    result_version: Mapped[int | None]
    result_mode: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(48))
