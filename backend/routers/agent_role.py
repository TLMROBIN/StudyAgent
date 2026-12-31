from __future__ import annotations

import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.dependencies import CurrentAdmin, CurrentChatParticipant, DbSession
from backend.models.agent_role import AgentRole, AgentRoleRevision
from backend.models.schemas import (
    AgentRoleCreate,
    AgentRoleEnabledUpdate,
    AgentRoleImportResult,
    AgentRolePilotClassroom,
    AgentRolePilotConfig,
    AgentRolePilotRead,
    AgentRolePilotRevision,
    AgentRolePilotUpdate,
    AgentRolePublicRead,
    AgentRoleRead,
    AgentRoleRevisionRead,
    AgentRoleTeacherDistillRead,
    AgentRoleTeacherInterview,
    AgentRoleUpdate,
)
from backend.models.system_config import SystemConfig
from backend.models.user import Classroom, User, UserRole
from backend.services.agent_role_service import (
    PILOT_CONFIG_KEY,
    RoleStyleError,
    agent_role_service,
    distill_teacher,
    parse_role_pilot,
    read_role_pilot,
    render_style_prompt,
    role_public_metadata,
)
from backend.services.audit_service import audit_service
from backend.subjects import is_valid_subject


router = APIRouter(prefix="/api/agent-roles", tags=["agent-roles"])
logger = logging.getLogger(__name__)
ROLE_DEFAULTS_PATH = Path(__file__).resolve().parent.parent / "data" / "agent_role_defaults.json"


def _revision_read(revision: AgentRoleRevision) -> AgentRoleRevisionRead:
    return AgentRoleRevisionRead(
        id=revision.id,
        revision=revision.revision,
        style_config=revision.style_config,
        renderer_version=revision.renderer_version,
        content_hash=revision.content_hash,
        created_at=revision.created_at,
    )


def _role_read(role: AgentRole, revision: AgentRoleRevision) -> AgentRoleRead:
    return AgentRoleRead(
        id=role.id,
        name=role.name,
        display_name=role.display_name,
        emoji=role.emoji,
        description=role.description,
        subjects=role.subjects,
        current_revision_id=revision.id,
        is_enabled=role.is_enabled,
        sort_order=role.sort_order,
        current_revision=_revision_read(revision),
        created_at=role.created_at,
        updated_at=role.updated_at,
        **role_public_metadata(revision.style_config),
    )


def _public_read(role: AgentRole, revision: AgentRoleRevision) -> AgentRolePublicRead:
    return AgentRolePublicRead(
        id=role.id,
        name=role.name,
        display_name=role.display_name,
        emoji=role.emoji,
        description=role.description,
        subjects=role.subjects,
        **role_public_metadata(revision.style_config),
    )


def _read_defaults() -> list[AgentRoleCreate]:
    try:
        raw = json.loads(ROLE_DEFAULTS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("agent_role_defaults.json unavailable: %s", exc)
        return []
    if not isinstance(raw, list):
        return []
    defaults: list[AgentRoleCreate] = []
    for item in raw:
        try:
            defaults.append(AgentRoleCreate.model_validate(item))
        except ValueError as exc:
            logger.warning("invalid default agent role ignored: %s", exc)
    return defaults


@router.get("/role-defaults", response_model=list[AgentRoleCreate])
def get_role_defaults(current_user: CurrentAdmin) -> list[AgentRoleCreate]:
    return _read_defaults()


@router.post("/import-defaults", response_model=AgentRoleImportResult)
def import_role_defaults(db: DbSession, current_user: CurrentAdmin, request: Request) -> AgentRoleImportResult:
    created = 0
    skipped = 0
    for payload in _read_defaults():
        if db.scalar(select(AgentRole.id).where(AgentRole.name == payload.name)) is not None:
            skipped += 1
            continue
        agent_role_service.create_role(db, payload, created_by=current_user.id)
        created += 1
    db.commit()
    audit_service.log(
        db,
        actor=current_user,
        action="import_agent_role_defaults",
        target_type="agent_role",
        target_id=None,
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"created": created, "skipped": skipped},
    )
    return AgentRoleImportResult(created=created, skipped=skipped)


@router.get("/enabled", response_model=list[AgentRolePublicRead])
def list_enabled_roles(subject: str, db: DbSession, current_user: CurrentChatParticipant) -> list[AgentRolePublicRead]:
    if not is_valid_subject(subject):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported subject")
    return [_public_read(role, revision) for role, revision in agent_role_service.list_enabled(db, subject, current_user)]


def _pilot_read(db: DbSession, config: AgentRolePilotConfig) -> AgentRolePilotRead:
    return AgentRolePilotRead(
        **config.model_dump(),
        classrooms=[
            AgentRolePilotClassroom(id=row.id, grade=row.grade, name=row.name)
            for row in db.scalars(select(Classroom).order_by(Classroom.grade, Classroom.name, Classroom.id))
        ],
        enabled_revisions=[
            AgentRolePilotRevision(
                **_public_read(role, revision).model_dump(),
                revision_id=revision.id, revision=revision.revision, renderer_version=revision.renderer_version,
            )
            for role, revision in agent_role_service.list_roles(db) if role.is_enabled
        ],
    )


@router.get("/pilot", response_model=AgentRolePilotRead)
def get_role_pilot(db: DbSession, current_user: CurrentAdmin) -> AgentRolePilotRead:
    return _pilot_read(db, read_role_pilot(db))


@router.put("/pilot", response_model=AgentRolePilotRead)
def put_role_pilot(
    payload: AgentRolePilotUpdate, db: DbSession, current_user: CurrentAdmin, request: Request,
) -> AgentRolePilotRead:
    row = db.get(SystemConfig, PILOT_CONFIG_KEY, populate_existing=True)
    current = parse_role_pilot(row)
    if current.revision != payload.expected_revision:
        raise HTTPException(409, "角色试行配置已更新，请刷新后重试")
    if payload.enabled and (not payload.subjects or (payload.scope == "classrooms" and not payload.classroom_ids)):
        raise HTTPException(422, "开启角色试行需要学科和有效的开放范围")
    if payload.enabled:
        _check_classrooms(db, payload.classroom_ids)
        enabled = {revision.id for role, revision in agent_role_service.list_roles(db) if role.is_enabled}
        if not set(payload.approved_revision_ids) <= enabled:
            raise HTTPException(422, "获准修订必须是已启用角色的当前修订")
    config = AgentRolePilotConfig(**payload.model_dump(exclude={"expected_revision"}), revision=current.revision + 1)
    values = {"value": config.model_dump_json(), "is_secret": False, "updated_by": current_user.id}
    if row is None:
        db.add(SystemConfig(key=PILOT_CONFIG_KEY, **values))
    else:
        changed = db.execute(update(SystemConfig).where(
            SystemConfig.key == PILOT_CONFIG_KEY, SystemConfig.value == row.value,
            SystemConfig.is_secret == row.is_secret,
        ).values(**values))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "角色试行配置已更新，请刷新后重试")
    try:
        audit_service.log(
            db, actor=current_user, action="update_agent_role_pilot", target_type="system_config",
            target_id=PILOT_CONFIG_KEY, result="success",
            ip_address=request.client.host if request.client else None, detail=config.model_dump(),
        )
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "角色试行配置已更新，请刷新后重试") from exc
    return _pilot_read(db, config)


def _check_classrooms(db: DbSession, ids: list[int]) -> None:
    if ids and set(db.scalars(select(Classroom.id).where(Classroom.id.in_(ids)))) != set(ids):
        raise HTTPException(422, "班级范围含无效班级")


@router.post("/distill-teacher", response_model=AgentRoleTeacherDistillRead)
def distill_teacher_role(
    payload: AgentRoleTeacherInterview, db: DbSession, current_user: CurrentAdmin, request: Request,
) -> AgentRoleTeacherDistillRead:
    try:
        card, previews = distill_teacher(payload)
        rendered, _ = render_style_prompt(card.style_config)
    except (ValidationError, RoleStyleError) as exc:
        raise HTTPException(422, str(exc)) from exc
    draft = None
    if payload.save_as_draft:
        _check_classrooms(db, payload.target_classroom_ids)
        if payload.teacher_user_id is not None and not db.scalar(select(User.id).where(
            User.id == payload.teacher_user_id, User.role == UserRole.TEACHER, User.is_active.is_(True),
        )):
            raise HTTPException(422, "请选择有效的教师账号")
        try:
            role, revision = agent_role_service.create_role(db, card, created_by=current_user.id)
            audit_service.log(
                db, actor=current_user, action="distill_teacher_agent_role", target_type="agent_role",
                target_id=str(role.id), result="success", ip_address=request.client.host if request.client else None,
                detail={"revision_id": revision.id, "is_enabled": False},
            )
        except (ValueError, IntegrityError) as exc:
            db.rollback()
            raise HTTPException(409, "角色名称已存在") from exc
        draft = _role_read(role, revision)
    return AgentRoleTeacherDistillRead(
        compiled_style_config=card.style_config, rendered_prompt=rendered,
        rendered_chars=len(rendered), previews=previews, draft=draft,
    )


@router.get("/", response_model=list[AgentRoleRead])
def list_roles(db: DbSession, current_user: CurrentAdmin) -> list[AgentRoleRead]:
    return [_role_read(role, revision) for role, revision in agent_role_service.list_roles(db)]


@router.post("/", response_model=AgentRoleRead, status_code=status.HTTP_201_CREATED)
def create_role(payload: AgentRoleCreate, db: DbSession, current_user: CurrentAdmin, request: Request) -> AgentRoleRead:
    try:
        role, revision = agent_role_service.create_role(db, payload, created_by=current_user.id)
        db.commit()
    except RoleStyleError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.refresh(role)
    db.refresh(revision)
    audit_service.log(
        db,
        actor=current_user,
        action="create_agent_role",
        target_type="agent_role",
        target_id=str(role.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"name": role.name, "revision": revision.revision, "content_hash": revision.content_hash},
    )
    return _role_read(role, revision)


@router.put("/{role_id}", response_model=AgentRoleRead)
def update_role(
    role_id: int,
    payload: AgentRoleUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> AgentRoleRead:
    role = db.get(AgentRole, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    before_revision_id = role.current_revision_id
    try:
        role, revision = agent_role_service.update_role(db, role, payload, created_by=current_user.id)
    except RoleStyleError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    db.refresh(role)
    db.refresh(revision)
    audit_service.log(
        db,
        actor=current_user,
        action="update_agent_role",
        target_type="agent_role",
        target_id=str(role.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={
            "name": role.name,
            "previous_revision_id": before_revision_id,
            "revision": revision.revision,
            "content_hash": revision.content_hash,
        },
    )
    return _role_read(role, revision)


@router.put("/{role_id}/enabled", response_model=AgentRoleRead)
def set_role_enabled(
    role_id: int,
    payload: AgentRoleEnabledUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> AgentRoleRead:
    role = db.get(AgentRole, role_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    revision = agent_role_service.get_revision(db, role.current_revision_id)
    if revision is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Role has no active revision")
    role.is_enabled = payload.is_enabled
    db.add(role)
    db.commit()
    db.refresh(role)
    audit_service.log(
        db,
        actor=current_user,
        action="enable_agent_role" if payload.is_enabled else "disable_agent_role",
        target_type="agent_role",
        target_id=str(role.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"name": role.name, "is_enabled": role.is_enabled},
    )
    return _role_read(role, revision)


@router.get("/{role_id}/revisions", response_model=list[AgentRoleRevisionRead])
def list_role_revisions(role_id: int, db: DbSession, current_user: CurrentAdmin) -> list[AgentRoleRevisionRead]:
    if db.get(AgentRole, role_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    return [_revision_read(revision) for revision in agent_role_service.list_revisions(db, role_id)]
