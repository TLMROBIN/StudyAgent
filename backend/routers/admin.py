from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Body, File, HTTPException, Request, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from backend.dependencies import CurrentAdmin, DbSession
from backend.grade_utils import format_grade_label
from backend.models.audit_log import AuditLog
from backend.models.conversation import Conversation, Message
from backend.models.feedback import ReleaseNote, StudentFeedback, StudentFeedbackBan
from backend.models.notification import Notification
from backend.models.system_config import SystemConfig
from backend.models.schemas import (
    AdminFeedbackRead,
    AuditLogRead,
    ClassroomOptionRead,
    ConversationArchiveListRead,
    ConversationArchiveMessageRead,
    ConversationArchiveRead,
    EnabledSubjectsRead,
    EnabledSubjectsWrite,
    FeedbackBanRead,
    FeedbackBanWrite,
    FeedbackReplyUpdate,
    NotificationRead,
    NotificationWrite,
    PasswordResetRequest,
    ReleaseNoteRead,
    ReleaseNoteWrite,
    UserCreate,
    UserImportIssue,
    UserImportResult,
    UserRead,
    UserUpdate,
    StudentChatBanWrite,
)
from backend.models.user import Classroom, User, UserRole
from backend.services.account_service import build_generated_username
from backend.services.audit_service import audit_service
from backend.services.auth_service import auth_service
from backend.services.filter_service import filter_service
from backend.services.student_grade_service import student_grade_service
from backend.services.system_config_service import system_config_service
from backend.services.chat_permission_service import set_student_chat_restriction
from backend.routers.feedback import _feedback_attachment_read, feedback_reply_is_unread

from backend.services.subject_availability_service import ENABLED_SUBJECTS_KEY, get_enabled_subjects
from backend.services.teach_back_service import revoke_active_episodes
from backend.subjects import SUBJECTS

router = APIRouter(prefix="/api/admin", tags=["admin"])
MANAGED_USER_ROLES = {UserRole.STUDENT, UserRole.TEACHER}


def _normalized_classroom_name(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _parse_managed_role(value: str | UserRole | None) -> UserRole | None:
    if isinstance(value, UserRole):
        return value if value in MANAGED_USER_ROLES else None
    normalized = str(value or "").strip().lower()
    mapping = {
        "student": UserRole.STUDENT,
        "学生": UserRole.STUDENT,
        "teacher": UserRole.TEACHER,
        "教师": UserRole.TEACHER,
    }
    return mapping.get(normalized)


def _validate_managed_user_fields(role: UserRole, *, grade: int | None, classroom_name: str | None, is_graduated: bool) -> None:
    if role not in MANAGED_USER_ROLES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only student and teacher accounts can be managed here")

    if role == UserRole.STUDENT:
        if grade not in {1, 2, 3} and not is_graduated:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Student grade must be 高一/高二/高三 or 毕业")
        if not classroom_name:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Student classroom is required")
        return

    if grade is not None or classroom_name is not None or is_graduated:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Teacher accounts do not use grade/classroom fields")


def _get_or_create_classroom(db: DbSession, grade: int | None, classroom_name: str | None) -> Classroom | None:
    if grade is None or not classroom_name:
        return None
    classroom = db.scalar(select(Classroom).where(Classroom.grade == grade, Classroom.name == classroom_name))
    if classroom:
        return classroom
    classroom = Classroom(grade=grade, name=classroom_name)
    db.add(classroom)
    db.commit()
    db.refresh(classroom)
    return classroom


def _notification_or_404(db: DbSession, notification_id: int) -> Notification:
    item = db.get(Notification, notification_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return item


def _feedback_or_404(db: DbSession, feedback_id: int) -> StudentFeedback:
    item = db.get(StudentFeedback, feedback_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not found")
    return item


def _release_note_or_404(db: DbSession, note_id: int) -> ReleaseNote:
    item = db.get(ReleaseNote, note_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Release note not found")
    return item


def _admin_feedback_read(db: DbSession, item: StudentFeedback) -> AdminFeedbackRead:
    student = item.student
    return AdminFeedbackRead(
        id=item.id,
        student_id=item.student_id,
        student_name=student.full_name if student else "",
        student_username=student.username if student else "",
        submitter_role=student.role if student else None,
        student_grade=student.grade if student else None,
        grade_label=student.grade_label if student else None,
        classroom_name=student.classroom_name if student else None,
        classroom_label=student.classroom_label if student else None,
        student_feedback_banned=student.feedback_ban is not None if student else False,
        content=item.content,
        attachments=[_feedback_attachment_read(attachment) for attachment in item.attachments],
        reply_content=item.reply_content,
        replied_by_name=item.replier.full_name if item.replier else None,
        replied_at=item.replied_at,
        student_unread=feedback_reply_is_unread(db, item, item.student_id),
        created_at=item.created_at,
        updated_at=item.updated_at,
        is_archived=item.is_archived,
        archived_at=item.archived_at,
    )


def _release_note_read(item: ReleaseNote) -> ReleaseNoteRead:
    return ReleaseNoteRead(
        id=item.id,
        title=item.title,
        content=item.content,
        is_published=item.is_published,
        is_read=True,
        published_at=item.published_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _feedback_ban_read(student_id: int, ban: StudentFeedbackBan | None) -> FeedbackBanRead:
    return FeedbackBanRead(
        student_id=student_id,
        is_banned=ban is not None,
        reason=ban.reason if ban else None,
        banned_at=ban.banned_at if ban else None,
    )


@router.get("/subjects", response_model=EnabledSubjectsRead)
def read_enabled_subjects(db: DbSession, current_user: CurrentAdmin) -> EnabledSubjectsRead:
    return EnabledSubjectsRead(available_subjects=list(SUBJECTS), enabled_subjects=get_enabled_subjects(db))


@router.put("/subjects", response_model=EnabledSubjectsRead)
def update_enabled_subjects(
    payload: EnabledSubjectsWrite,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> EnabledSubjectsRead:
    enabled = [subject for subject in SUBJECTS if subject in payload.enabled_subjects]
    previous = get_enabled_subjects(db)
    config = db.get(SystemConfig, ENABLED_SUBJECTS_KEY)
    if config is None:
        config = SystemConfig(key=ENABLED_SUBJECTS_KEY)
        db.add(config)
    config.value = json.dumps(enabled, ensure_ascii=False)
    config.updated_by = current_user.id
    if "物理" in previous and "物理" not in enabled:
        revoke_active_episodes(db)
    audit_service.log(
        db,
        actor=current_user,
        action="update_enabled_subjects",
        target_type="system_config",
        target_id=ENABLED_SUBJECTS_KEY,
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"previous": previous, "enabled_subjects": enabled},
    )
    return EnabledSubjectsRead(available_subjects=list(SUBJECTS), enabled_subjects=enabled)


@router.get("/notifications", response_model=list[NotificationRead])
def list_notifications(db: DbSession, current_user: CurrentAdmin) -> list[NotificationRead]:
    items = db.scalars(select(Notification).order_by(Notification.created_at.desc(), Notification.id.desc())).all()
    return [NotificationRead.model_validate(item) for item in items]


@router.post("/notifications", response_model=NotificationRead, status_code=status.HTTP_201_CREATED)
def create_notification(
    payload: NotificationWrite,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> NotificationRead:
    item = Notification(
        title=payload.title.strip(),
        content=payload.content.strip(),
        created_by=current_user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="create_notification",
        target_type="notification",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"title": item.title},
    )
    return NotificationRead.model_validate(item)


@router.put("/notifications/{notification_id}", response_model=NotificationRead)
def update_notification(
    notification_id: int,
    payload: NotificationWrite,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> NotificationRead:
    item = _notification_or_404(db, notification_id)
    item.title = payload.title.strip()
    item.content = payload.content.strip()
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="update_notification",
        target_type="notification",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"title": item.title},
    )
    return NotificationRead.model_validate(item)


@router.post("/notifications/{notification_id}/archive", response_model=NotificationRead)
def archive_notification(
    notification_id: int,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> NotificationRead:
    item = _notification_or_404(db, notification_id)
    if item.archived_at is None:
        item.archived_at = datetime.now(UTC)
        db.add(item)
        db.commit()
        db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="archive_notification",
        target_type="notification",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"title": item.title},
    )
    return NotificationRead.model_validate(item)


@router.get("/release-notes", response_model=list[ReleaseNoteRead])
def list_release_notes(db: DbSession, current_user: CurrentAdmin) -> list[ReleaseNoteRead]:
    notes = db.scalars(select(ReleaseNote).order_by(ReleaseNote.created_at.desc(), ReleaseNote.id.desc())).all()
    return [_release_note_read(note) for note in notes]


@router.post("/release-notes", response_model=ReleaseNoteRead, status_code=status.HTTP_201_CREATED)
def create_release_note(
    payload: ReleaseNoteWrite,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> ReleaseNoteRead:
    now = datetime.now(UTC)
    item = ReleaseNote(
        title=payload.title.strip(),
        content=payload.content.strip(),
        is_published=payload.is_published,
        published_at=now if payload.is_published else None,
        created_by=current_user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="create_release_note",
        target_type="release_note",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"title": item.title, "is_published": item.is_published},
    )
    return _release_note_read(item)


@router.put("/release-notes/{note_id}", response_model=ReleaseNoteRead)
def update_release_note(
    note_id: int,
    payload: ReleaseNoteWrite,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> ReleaseNoteRead:
    item = _release_note_or_404(db, note_id)
    was_published = item.is_published
    item.title = payload.title.strip()
    item.content = payload.content.strip()
    item.is_published = payload.is_published
    if payload.is_published and (not was_published or item.published_at is None):
        item.published_at = datetime.now(UTC)
    elif not payload.is_published:
        item.published_at = None
    elif payload.is_published and was_published:
        item.published_at = datetime.now(UTC)
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="update_release_note",
        target_type="release_note",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"title": item.title, "is_published": item.is_published},
    )
    return _release_note_read(item)


@router.get("/feedback", response_model=list[AdminFeedbackRead])
def list_feedback(db: DbSession, current_user: CurrentAdmin, include_archived: bool = False) -> list[AdminFeedbackRead]:
    query = (
        select(StudentFeedback)
        .options(
            selectinload(StudentFeedback.student).selectinload(User.classroom),
            selectinload(StudentFeedback.student).selectinload(User.feedback_ban),
            selectinload(StudentFeedback.replier),
            selectinload(StudentFeedback.attachments),
        )
        .order_by(StudentFeedback.created_at.desc(), StudentFeedback.id.desc())
    )
    if not include_archived:
        query = query.where(StudentFeedback.archived_at.is_(None))
    items = db.scalars(query).all()
    return [_admin_feedback_read(db, item) for item in items]


@router.put("/feedback/{feedback_id}/reply", response_model=AdminFeedbackRead)
def reply_feedback(
    feedback_id: int,
    payload: FeedbackReplyUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> AdminFeedbackRead:
    item = _feedback_or_404(db, feedback_id)
    item.reply_content = payload.reply_content.strip()
    item.replied_by = current_user.id
    item.replied_at = datetime.now(UTC)
    db.add(item)
    db.commit()
    item = db.scalars(
        select(StudentFeedback)
        .options(
            selectinload(StudentFeedback.student).selectinload(User.classroom),
            selectinload(StudentFeedback.student).selectinload(User.feedback_ban),
            selectinload(StudentFeedback.replier),
            selectinload(StudentFeedback.attachments),
        )
        .where(StudentFeedback.id == feedback_id)
    ).one()
    audit_service.log(
        db,
        actor=current_user,
        action="reply_feedback",
        target_type="student_feedback",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"student_id": item.student_id},
    )
    return _admin_feedback_read(db, item)


@router.post("/feedback/{feedback_id}/archive", response_model=AdminFeedbackRead)
def archive_feedback(
    feedback_id: int,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> AdminFeedbackRead:
    item = _feedback_or_404(db, feedback_id)
    if item.archived_at is None:
        item.archived_at = datetime.now(UTC)
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="archive_feedback",
        target_type="student_feedback",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"student_id": item.student_id},
    )
    return _admin_feedback_read(db, item)


@router.delete("/feedback/{feedback_id}/archive", response_model=AdminFeedbackRead)
def restore_feedback(
    feedback_id: int,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> AdminFeedbackRead:
    item = _feedback_or_404(db, feedback_id)
    if item.archived_at is not None:
        item.archived_at = None
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="restore_feedback",
        target_type="student_feedback",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"student_id": item.student_id},
    )
    return _admin_feedback_read(db, item)


@router.post("/feedback/students/{student_id}/ban", response_model=FeedbackBanRead)
def ban_student_feedback(
    student_id: int,
    payload: FeedbackBanWrite,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> FeedbackBanRead:
    student = db.get(User, student_id)
    if not student or student.role not in {UserRole.STUDENT, UserRole.TEACHER}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback user not found")
    ban = db.scalar(select(StudentFeedbackBan).where(StudentFeedbackBan.student_id == student_id).limit(1))
    if not ban:
        ban = StudentFeedbackBan(student_id=student_id, banned_by=current_user.id, banned_at=datetime.now(UTC))
    ban.reason = payload.reason.strip() if payload.reason else None
    ban.banned_by = current_user.id
    ban.banned_at = datetime.now(UTC)
    db.add(ban)
    db.commit()
    db.refresh(ban)
    audit_service.log(
        db,
        actor=current_user,
        action="ban_feedback",
        target_type="user",
        target_id=str(student_id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"reason": ban.reason},
    )
    return _feedback_ban_read(student_id, ban)


@router.delete("/feedback/students/{student_id}/ban", response_model=FeedbackBanRead)
def unban_student_feedback(
    student_id: int,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> FeedbackBanRead:
    student = db.get(User, student_id)
    if not student or student.role not in {UserRole.STUDENT, UserRole.TEACHER}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback user not found")
    ban = db.scalar(select(StudentFeedbackBan).where(StudentFeedbackBan.student_id == student_id).limit(1))
    if ban:
        db.delete(ban)
        db.commit()
        audit_service.log(
            db,
            actor=current_user,
            action="unban_feedback",
            target_type="user",
            target_id=str(student_id),
            result="success",
            ip_address=request.client.host if request.client else None,
        )
    return _feedback_ban_read(student_id, None)


def _ensure_generated_username_available(db: DbSession, username: str, *, exclude_user_id: int | None = None) -> None:
    statement = select(User).where(User.username == username)
    if exclude_user_id is not None:
        statement = statement.where(User.id != exclude_user_id)
    if db.scalar(statement.limit(1)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Generated username already exists: {username}")


def _apply_managed_user_payload(
    db: DbSession,
    user: User,
    *,
    full_name: str,
    role: UserRole,
    grade: int | None,
    classroom_name: str | None,
    is_graduated: bool,
    is_active: bool | None = None,
    exclude_user_id: int | None = None,
) -> None:
    normalized_name = full_name.strip()
    if not normalized_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Full name is required")
    normalized_classroom_name = _normalized_classroom_name(classroom_name)
    _validate_managed_user_fields(
        role,
        grade=grade,
        classroom_name=normalized_classroom_name,
        is_graduated=is_graduated,
    )

    if role == UserRole.STUDENT:
        classroom = _get_or_create_classroom(db, grade, normalized_classroom_name)
        username = build_generated_username(normalized_name, role, normalized_classroom_name)
        student_grade_service.apply_manual_grade_state(user, grade=grade, is_graduated=is_graduated)
        user.classroom_id = classroom.id if classroom else None
        user.must_change_password = False
    else:
        username = build_generated_username(normalized_name, role)
        user.grade = None
        user.graduated_at = None
        user.last_grade_promotion_year = None
        user.classroom_id = None
        user.must_change_password = False

    _ensure_generated_username_available(db, username, exclude_user_id=exclude_user_id)
    user.username = username
    user.student_no = None
    user.full_name = normalized_name
    user.role = role
    if is_active is not None:
        user.is_active = is_active


@router.get("/users", response_model=list[UserRead])
def list_users(
    db: DbSession,
    current_user: CurrentAdmin,
    grade: str | None = None,
    classroom_name: str | None = None,
    keyword: str | None = None,
) -> list[UserRead]:
    statement = select(User).options(selectinload(User.classroom)).order_by(User.created_at.desc())

    normalized_grade = (grade or "").strip().lower()
    if normalized_grade in {"1", "2", "3"}:
        statement = statement.where(User.grade == int(normalized_grade), User.graduated_at.is_(None))
    elif normalized_grade == "unset":
        statement = statement.where(User.grade.is_(None), User.graduated_at.is_(None))
    elif normalized_grade == "graduated":
        statement = statement.where(User.graduated_at.is_not(None))

    normalized_classroom_name = _normalized_classroom_name(classroom_name)
    if normalized_classroom_name:
        statement = statement.join(User.classroom).where(Classroom.name.contains(normalized_classroom_name))

    normalized_keyword = (keyword or "").strip()
    if normalized_keyword:
        statement = statement.where(User.full_name.contains(normalized_keyword))

    users = db.scalars(statement).all()
    return [UserRead.model_validate(user) for user in users]


@router.put("/users/{student_id}/chat-ban", response_model=UserRead)
def ban_student_chat(
    student_id: int, payload: StudentChatBanWrite, db: DbSession,
    current_user: CurrentAdmin, request: Request,
) -> UserRead:
    student = db.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="学生不存在")
    set_student_chat_restriction(
        db, student=student, actor=current_user, until=payload.until, reason=payload.reason,
        ip_address=request.client.host if request.client else None,
    )
    revoke_active_episodes(db, owner_id=student.id)
    db.commit()
    db.refresh(student)
    return UserRead.model_validate(student)


@router.delete("/users/{student_id}/chat-ban", response_model=UserRead)
def unban_student_chat(
    student_id: int, db: DbSession, current_user: CurrentAdmin, request: Request,
) -> UserRead:
    student = db.get(User, student_id)
    if student is None:
        raise HTTPException(status_code=404, detail="学生不存在")
    set_student_chat_restriction(
        db, student=student, actor=current_user, until=None,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(student)
    return UserRead.model_validate(student)


@router.get("/classrooms", response_model=list[ClassroomOptionRead])
def list_classrooms(
    db: DbSession,
    current_user: CurrentAdmin,
    grade: str | None = None,
) -> list[ClassroomOptionRead]:
    statement = select(Classroom).order_by(Classroom.grade.asc(), Classroom.name.asc())
    normalized_grade = (grade or "").strip().lower()
    if normalized_grade in {"1", "2", "3"}:
        statement = statement.where(Classroom.grade == int(normalized_grade))
    elif normalized_grade in {"unset", "graduated"}:
        return []

    classrooms = db.scalars(statement).all()
    return [
        ClassroomOptionRead(
            id=classroom.id,
            grade=classroom.grade,
            name=classroom.name,
            label=f"{format_grade_label(classroom.grade) or ''}{classroom.name}",
        )
        for classroom in classrooms
    ]


@router.post("/users", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def create_user(payload: UserCreate, db: DbSession, current_user: CurrentAdmin, request: Request) -> UserRead:
    role = _parse_managed_role(payload.role)
    if role is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only student and teacher accounts can be created here")

    user = User(
        username="pending",
        student_no=None,
        full_name=payload.full_name.strip(),
        role=role,
        password_hash="sso-managed",
        classroom_id=None,
        must_change_password=False,
    )
    _apply_managed_user_payload(
        db,
        user,
        full_name=payload.full_name,
        role=role,
        grade=payload.grade,
        classroom_name=payload.classroom_name,
        is_graduated=payload.is_graduated,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    audit_service.log(
        db,
        actor=current_user,
        action="create_user",
        target_type="user",
        target_id=str(user.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"role": user.role.value, "username": user.username},
    )
    return UserRead.model_validate(user)


@router.put("/users/{user_id}", response_model=UserRead)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> UserRead:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if user.role == UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Admin account cannot be edited here")

    role = _parse_managed_role(payload.role)
    if role is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only student and teacher accounts can be edited here")

    _apply_managed_user_payload(
        db,
        user,
        full_name=payload.full_name,
        role=role,
        grade=payload.grade,
        classroom_name=payload.classroom_name,
        is_graduated=payload.is_graduated,
        is_active=payload.is_active,
        exclude_user_id=user_id,
    )
    if user.role != UserRole.STUDENT or not user.is_active:
        revoke_active_episodes(db, owner_id=user.id)
    db.add(user)
    db.commit()
    db.refresh(user)
    if not user.is_active:
        # 停用即吊销全部 refresh family，避免重新启用后旧设备会话自动复活
        auth_service.revoke_all_families(user.id)
    audit_service.log(
        db,
        actor=current_user,
        action="update_user",
        target_type="user",
        target_id=str(user.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={
            "username": user.username,
            "role": user.role.value,
            "grade": user.grade,
            "classroom_name": user.classroom_name,
            "is_active": user.is_active,
        },
    )
    return UserRead.model_validate(user)


@router.delete("/users/{user_id}")
def delete_user(user_id: int, db: DbSession, current_user: CurrentAdmin, request: Request) -> dict[str, str]:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if user.id == current_user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete current admin account")
    if user.role == UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Admin account cannot be deleted here")
    if user.role == UserRole.STUDENT:
        has_archived_conversations = db.scalar(select(Conversation.id).where(Conversation.student_id == user.id).limit(1))
        if has_archived_conversations is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Student with archived conversations cannot be deleted; deactivate the account instead",
            )

    username = user.username
    db.delete(user)
    db.commit()
    audit_service.log(
        db,
        actor=current_user,
        action="delete_user",
        target_type="user",
        target_id=str(user_id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"username": username},
    )
    return {"status": "ok"}


@router.post("/users/reset-password", response_model=UserRead)
def reset_password(payload: PasswordResetRequest, db: DbSession, current_user: CurrentAdmin, request: Request) -> UserRead:
    raise HTTPException(status_code=409, detail="本地密码已停用，请在统一目录管理统一账号")


def _parse_import_rows(file_name: str, content: bytes) -> list[dict[str, str]]:
    suffix = (file_name or "").lower().rsplit(".", 1)[-1]
    if suffix == "csv":
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
        return [dict(row) for row in reader]
    if suffix == "xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="缺少 openpyxl，当前无法解析 xlsx") from exc

        workbook = load_workbook(io.BytesIO(content))
        sheet = workbook.active
        headers = [str(cell.value).strip() if cell.value else "" for cell in sheet[1]]
        return [{headers[index]: str(value).strip() if value is not None else "" for index, value in enumerate(row)} for row in sheet.iter_rows(min_row=2, values_only=True)]
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only csv/xlsx supported")


def _import_users(file_name: str, content: bytes, db: DbSession, current_user: CurrentAdmin, request: Request | None) -> UserImportResult:
    rows = _parse_import_rows(file_name, content)
    created = 0
    skipped_existing = 0
    invalid = 0
    issues: list[UserImportIssue] = []
    seen_usernames: set[str] = set()

    for index, row in enumerate(rows, start=2):
        full_name = (row.get("full_name") or row.get("姓名") or "").strip()
        if not full_name:
            invalid += 1
            issues.append(UserImportIssue(row_number=index, full_name=None, login_account=None, reason="missing_full_name"))
            continue

        role = _parse_managed_role(row.get("role") or row.get("身份"))
        if role is None:
            invalid += 1
            issues.append(UserImportIssue(row_number=index, full_name=full_name, login_account=None, reason="invalid_role"))
            continue

        classroom_name = _normalized_classroom_name(row.get("class_name") or row.get("班级"))
        if role == UserRole.TEACHER:
            grade = None
            classroom_name = None
        else:
            raw_grade = (row.get("grade") or row.get("年级") or "").strip()
            try:
                grade = int(raw_grade) if raw_grade else None
            except ValueError:
                invalid += 1
                issues.append(UserImportIssue(row_number=index, full_name=full_name, login_account=None, reason="invalid_grade"))
                continue

        try:
            username = build_generated_username(full_name, role, classroom_name)
            _validate_managed_user_fields(role, grade=grade, classroom_name=classroom_name, is_graduated=False)
        except (HTTPException, ValueError) as exc:
            invalid += 1
            reason = exc.detail if isinstance(exc, HTTPException) else str(exc)
            issues.append(UserImportIssue(row_number=index, full_name=full_name, login_account=None, reason=reason))
            continue

        if username in seen_usernames:
            invalid += 1
            issues.append(UserImportIssue(row_number=index, full_name=full_name, login_account=username, reason="duplicate_login_account_in_file"))
            continue
        seen_usernames.add(username)

        existing = db.scalar(select(User).where(User.username == username).limit(1))
        if existing:
            skipped_existing += 1
            issues.append(UserImportIssue(row_number=index, full_name=full_name, login_account=username, reason="login_account_already_exists"))
            continue

        user = User(
            username=username,
            student_no=None,
            full_name=full_name,
            role=role,
            password_hash="sso-managed",
            must_change_password=False,
        )
        _apply_managed_user_payload(
            db,
            user,
            full_name=full_name,
            role=role,
            grade=grade,
            classroom_name=classroom_name,
            is_graduated=False,
        )
        db.add(user)
        created += 1

    db.commit()
    audit_service.log(
        db,
        actor=current_user,
        action="import_users",
        target_type="batch",
        target_id=None,
        result="success",
        ip_address=request.client.host if request and request.client else None,
        detail={"created": created, "rows": len(rows), "skipped_existing": skipped_existing, "invalid": invalid},
    )
    return UserImportResult(rows=len(rows), created=created, skipped_existing=skipped_existing, invalid=invalid, issues=issues[:50])


@router.post("/users/import", response_model=UserImportResult)
async def import_users(
    file: UploadFile = File(...),
    db: DbSession = None,
    current_user: CurrentAdmin = None,
    request: Request = None,
) -> UserImportResult:
    content = await file.read()
    return _import_users(file.filename or "", content, db, current_user, request)


@router.post("/students/import", response_model=UserImportResult)
async def import_students_legacy(
    file: UploadFile = File(...),
    db: DbSession = None,
    current_user: CurrentAdmin = None,
    request: Request = None,
) -> UserImportResult:
    content = await file.read()
    return _import_users(file.filename or "", content, db, current_user, request)


def _conversation_archive_query(
    *,
    student_id: int | None = None,
    student_name: str | None = None,
    subject: str | None = None,
    deleted_by_student: bool | None = None,
):
    query = (
        select(Conversation)
        .options(
            selectinload(Conversation.student).selectinload(User.classroom),
            selectinload(Conversation.messages),
        )
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    )
    if student_id is not None:
        query = query.where(Conversation.student_id == student_id)
    normalized_student_name = (student_name or "").strip()
    if normalized_student_name:
        query = query.join(Conversation.student).where(User.full_name.contains(normalized_student_name))
    normalized_subject = (subject or "").strip()
    if normalized_subject:
        query = query.where(Conversation.subject == normalized_subject)
    if deleted_by_student is True:
        query = query.where(Conversation.deleted_by_student_at.is_not(None))
    elif deleted_by_student is False:
        query = query.where(Conversation.deleted_by_student_at.is_(None))
    return query


def _archive_message_read(message: Message) -> ConversationArchiveMessageRead:
    return ConversationArchiveMessageRead(
        id=message.id,
        role=message.role,
        content=message.content,
        turn_index=message.turn_index,
        guidance_stage=message.guidance_stage,
        llm_model_key=message.llm_model_key,
        agent_role_snapshot=message.agent_role_snapshot,
        created_at=message.created_at,
    )


def _archive_read(conversation: Conversation) -> ConversationArchiveRead:
    student = conversation.student
    return ConversationArchiveRead(
        id=conversation.id,
        student_id=conversation.student_id,
        student_name=student.full_name if student else "",
        student_username=student.username if student else "",
        student_grade=student.grade if student else None,
        grade_label=student.grade_label if student else None,
        classroom_name=student.classroom_name if student else None,
        classroom_label=student.classroom_label if student else None,
        subject=conversation.subject,
        topic=conversation.topic,
        guidance_stage=conversation.guidance_stage,
        resolved=conversation.resolved,
        duration_seconds=conversation.duration_seconds,
        deleted_by_student=conversation.deleted_by_student_at is not None,
        deleted_by_student_at=conversation.deleted_by_student_at,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        messages=[_archive_message_read(message) for message in conversation.messages],
    )


@router.get("/conversation-archive", response_model=ConversationArchiveListRead)
def list_conversation_archive(
    db: DbSession,
    current_user: CurrentAdmin,
    student_id: int | None = None,
    student_name: str | None = None,
    subject: str | None = None,
    deleted_by_student: bool | None = None,
    page: int = 1,
    page_size: int = 20,
) -> ConversationArchiveListRead:
    bounded_page = max(1, page)
    bounded_page_size = max(1, min(page_size, 100))
    base_query = _conversation_archive_query(
        student_id=student_id,
        student_name=student_name,
        subject=subject,
        deleted_by_student=deleted_by_student,
    )
    total = db.scalar(select(func.count()).select_from(base_query.order_by(None).subquery())) or 0
    rows = db.scalars(
        base_query.offset((bounded_page - 1) * bounded_page_size).limit(bounded_page_size)
    ).all()
    return ConversationArchiveListRead(
        items=[_archive_read(row) for row in rows],
        total=total,
        page=bounded_page,
        page_size=bounded_page_size,
    )


@router.get("/conversation-archive/export")
def export_conversation_archive(
    db: DbSession,
    current_user: CurrentAdmin,
    student_id: int | None = None,
    student_name: str | None = None,
    subject: str | None = None,
    deleted_by_student: bool | None = None,
) -> Response:
    rows = db.scalars(
        _conversation_archive_query(
            student_id=student_id,
            student_name=student_name,
            subject=subject,
            deleted_by_student=deleted_by_student,
        )
    ).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "conversation_id",
            "student_id",
            "student_name",
            "student_username",
            "grade_label",
            "classroom_label",
            "subject",
            "topic",
            "conversation_created_at",
            "conversation_updated_at",
            "deleted_by_student",
            "deleted_by_student_at",
            "message_id",
            "message_role",
            "turn_index",
            "message_guidance_stage",
            "message_llm_model_key",
            "message_agent_role_name",
            "message_agent_role_revision",
            "message_created_at",
            "message_content",
        ]
    )
    for conversation in rows:
        archive = _archive_read(conversation)
        messages = archive.messages or [None]
        for message in messages:
            writer.writerow(
                [
                    archive.id,
                    archive.student_id,
                    archive.student_name,
                    archive.student_username,
                    archive.grade_label or "",
                    archive.classroom_label or "",
                    archive.subject,
                    archive.topic,
                    archive.created_at.isoformat(),
                    archive.updated_at.isoformat(),
                    "true" if archive.deleted_by_student else "false",
                    archive.deleted_by_student_at.isoformat() if archive.deleted_by_student_at else "",
                    message.id if message else "",
                    message.role.value if message else "",
                    message.turn_index if message else "",
                    message.guidance_stage.value if message else "",
                    message.llm_model_key if message and message.llm_model_key else "",
                    (message.agent_role_snapshot or {}).get("display_name", "") if message else "",
                    (message.agent_role_snapshot or {}).get("revision", "") if message else "",
                    message.created_at.isoformat() if message else "",
                    message.content if message else "",
                ]
            )
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="conversation-archive.csv"'},
    )


@router.get("/filter-rules/status")
def filter_rules_status(current_user: CurrentAdmin) -> dict[str, object]:
    """查看过滤规则引擎当前状态（规则来源、启用数量、错误信息）。"""
    return filter_service.rules_status()


@router.post("/filter-rules/reload")
def reload_filter_rules(db: DbSession, current_user: CurrentAdmin, request: Request) -> dict[str, object]:
    """强制重载过滤规则配置文件（backend/data/filter_rules.json）。

    配置缺失/损坏时引擎会回退到内置默认规则（fail-closed），
    返回体中的 source/error 字段可用于判断实际生效的规则来源。
    """
    payload = filter_service.reload_rules()
    audit_service.log(
        db,
        actor=current_user,
        action="reload_filter_rules",
        target_type="filter_rules",
        target_id=None,
        result="success" if payload.get("error") is None else "fallback_builtin",
        ip_address=request.client.host if request.client else None,
        detail=payload,
    )
    return payload


@router.get("/audit-logs", response_model=list[AuditLogRead])
def list_audit_logs(
    limit: int = 200,
    action: str | None = None,
    result: str | None = None,
    db: DbSession = None,
    current_user: CurrentAdmin = None,
) -> list[AuditLogRead]:
    query = select(AuditLog).options(selectinload(AuditLog.actor)).order_by(AuditLog.created_at.desc()).limit(limit)
    if action:
        query = query.where(AuditLog.action == action)
    if result:
        query = query.where(AuditLog.result == result)
    rows = db.scalars(query).all()
    return [AuditLogRead.model_validate(row) for row in rows]


@router.get("/system-config")
def get_system_config(current_user: CurrentAdmin) -> dict[str, object]:
    """返回可配置系统参数白名单的元数据 + 当前值 + 来源（db/env/default）。

    secret 项只返回掩码（保留后 4 位）与 has_value 标志，绝不返回明文。
    """
    return {"items": system_config_service.describe_items()}


@router.put("/system-config")
def update_system_config(
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
    payload: dict[str, object] = Body(...),
) -> dict[str, object]:
    """批量更新系统参数（仅白名单内 key 可写）。

    secret 项 value 为空串/null 表示“不覆盖”；审计日志只记录 key 与掩码值，
    不记录 secret 明文。
    """
    try:
        changed = system_config_service.set_many(
            db,
            payload,
            user_id=current_user.id,
            ip_address=request.client.host if request.client else None,
            actor=current_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"changed": changed, "items": system_config_service.describe_items()}
