from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Column, DateTime, Enum as SqlEnum, ForeignKey, Integer, String, Table, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.database import Base
from backend.grade_utils import format_grade_label
from backend.models.base import TimestampMixin
from backend.time_utils import assume_utc


class UserRole(str, Enum):
    STUDENT = "student"
    TEACHER = "teacher"
    ADMIN = "admin"


teacher_classes = Table(
    "teacher_classes",
    Base.metadata,
    Column("teacher_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("classroom_id", ForeignKey("classrooms.id", ondelete="CASCADE"), primary_key=True),
)


class Classroom(TimestampMixin, Base):
    __tablename__ = "classrooms"
    __table_args__ = (UniqueConstraint("grade", "name", name="uq_classroom_grade_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    grade: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String(50), index=True)

    students: Mapped[list["User"]] = relationship(back_populates="classroom", cascade="all, delete-orphan")
    teachers: Mapped[list["User"]] = relationship(secondary=teacher_classes, back_populates="teacher_classrooms")


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    student_no: Mapped[str | None] = mapped_column(String(32), unique=True, index=True, nullable=True)
    full_name: Mapped[str] = mapped_column(String(64))
    role: Mapped[UserRole] = mapped_column(SqlEnum(UserRole), index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    grade: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_grade_promotion_year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    graduated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    classroom_id: Mapped[int | None] = mapped_column(ForeignKey("classrooms.id", ondelete="SET NULL"), nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    chat_banned_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    chat_ban_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    user_notice_accepted_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_notice_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    classroom: Mapped[Classroom | None] = relationship(back_populates="students")
    teacher_classrooms: Mapped[list[Classroom]] = relationship(secondary=teacher_classes, back_populates="teachers")
    campus_identities: Mapped[list["CampusIdentity"]] = relationship(cascade="all, delete-orphan")
    conversations: Mapped[list["Conversation"]] = relationship(back_populates="student", cascade="all, delete-orphan")
    uploaded_documents: Mapped[list["KnowledgeDocument"]] = relationship(back_populates="creator")
    created_agent_configs: Mapped[list["AgentConfig"]] = relationship(back_populates="creator")
    created_llm_provider_configs: Mapped[list["LLMProviderConfig"]] = relationship(back_populates="creator")
    created_llm_provider_accounts: Mapped[list["LLMProviderAccount"]] = relationship(back_populates="creator")
    created_llm_model_configs: Mapped[list["LLMModelConfig"]] = relationship(back_populates="creator")
    created_notifications: Mapped[list["Notification"]] = relationship(back_populates="creator")
    feedback_items: Mapped[list["StudentFeedback"]] = relationship(
        back_populates="student",
        foreign_keys="StudentFeedback.student_id",
        cascade="all, delete-orphan",
    )
    feedback_ban: Mapped["StudentFeedbackBan | None"] = relationship(
        back_populates="student",
        foreign_keys="StudentFeedbackBan.student_id",
        cascade="all, delete-orphan",
        uselist=False,
    )

    @property
    def chat_banned(self) -> bool:
        return (
            self.role == UserRole.STUDENT
            and self.chat_banned_until is not None
            and assume_utc(self.chat_banned_until) > datetime.now(UTC)
        )

    @property
    def is_graduated(self) -> bool:
        return self.role == UserRole.STUDENT and self.graduated_at is not None and self.grade is None

    @property
    def grade_label(self) -> str | None:
        return format_grade_label(self.grade, graduated=self.is_graduated)

    @property
    def classroom_name(self) -> str | None:
        return self.classroom.name if self.classroom else None

    @property
    def classroom_label(self) -> str | None:
        if self.is_graduated:
            return "毕业"
        grade_label = self.grade_label
        if self.classroom:
            if grade_label is not None:
                return f"{grade_label}{self.classroom.name}"
            return self.classroom.name
        return grade_label


class CampusIdentity(Base):
    __tablename__ = "campus_identities"
    __table_args__ = (
        UniqueConstraint("school_id", "external_id"),
        UniqueConstraint("school_id", "number"),
        UniqueConstraint("school_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    school_id: Mapped[str] = mapped_column(String(128))
    external_id: Mapped[str | None] = mapped_column(String(128))
    number: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


class CampusRosterStudent(Base):
    __tablename__ = "campus_roster_students"

    school_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    number: Mapped[str] = mapped_column(String(64), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(64))
    classroom_id: Mapped[int | None] = mapped_column(
        ForeignKey("classrooms.id", name="fk_campus_roster_students_classroom_id", ondelete="SET NULL")
    )
    classroom: Mapped[Classroom | None] = relationship()


class CampusRosterTeacher(Base):
    __tablename__ = "campus_roster_teachers"
    __table_args__ = (UniqueConstraint("school_id", "username"),)

    school_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    number: Mapped[str] = mapped_column(String(64), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(64))
    username: Mapped[str] = mapped_column(String(64))


if TYPE_CHECKING:
    from backend.models.agent_config import AgentConfig
    from backend.models.conversation import Conversation
    from backend.models.knowledge import KnowledgeDocument
    from backend.models.llm_account import LLMProviderAccount
    from backend.models.llm_model import LLMModelConfig
    from backend.models.llm_provider import LLMProviderConfig
    from backend.models.notification import Notification
    from backend.models.feedback import StudentFeedback, StudentFeedbackBan
