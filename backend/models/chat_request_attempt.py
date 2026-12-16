from __future__ import annotations

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.models.base import TimestampMixin


class ChatRequestAttempt(TimestampMixin, Base):
    __tablename__ = "chat_request_attempts"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id_hash", name="uq_chat_request_attempt_owner_request"),
        UniqueConstraint("previous_attempt_id", name="uq_chat_request_attempt_previous"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    request_id_hash: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    user_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    assistant_message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    previous_attempt_id: Mapped[int | None] = mapped_column(ForeignKey("chat_request_attempts.id", ondelete="SET NULL"))
