"""Student self-service and administrator summaries for the optional question profile trial."""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime
import hmac
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import delete, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.config import get_settings
from backend.dependencies import CurrentAdmin, CurrentStudent, DbSession
from backend.models.audit_log import AuditLog
from backend.models.question_profile import (
    QuestionProfileEvidence as Evidence,
    QuestionProfileFeedback as Feedback,
    QuestionProfilePreference as Preference,
)
from backend.models.user import Classroom, User, UserRole
from backend.services import question_profile_service as profiles
from backend.services.question_profile_collector import question_profile_collector

Subject = Literal["物理", "语文"]
Reason = Literal[
    "wrong_source", "wrong_action", "wrong_context",
    "from_teacher_or_template", "from_assistant_option", "wrong_image_or_question", "solved_on_paper",
]
IfMatch = Annotated[str | None, Header(alias="If-Match", max_length=24)]
EvidenceId = Annotated[int, Path(gt=0, le=2**63 - 1)]


class NoStoreRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request):
            try:
                response = await handler(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": "提问记录请求字段无效"})
            except StarletteHTTPException as exc:
                response = await http_exception_handler(request, exc)
            except SQLAlchemyError:
                response = JSONResponse(status_code=503, content={"detail": "提问画像暂不可用"})
            response.headers["Cache-Control"] = "no-store"
            return response

        return route


router = APIRouter(prefix="/api/question-profile", tags=["question-profile"], route_class=NoStoreRoute)


class PreferenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_enabled: StrictBool
    teacher_share_enabled: Literal[False] = False
    history_enabled: Literal[False] = False
    notice_version: Literal[profiles.LEGACY_NOTICE_VERSION, profiles.NOTICE_VERSION] | None = None
    ai_enabled: StrictBool = False


class ObservationFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: Subject
    observation_id: str = Field(min_length=1, max_length=64)
    rating: Literal["accurate", "inaccurate"] | None


class EvidenceCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["correct", "undo_correction"]
    reason_code: Reason | None = None


class ConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    all_students: StrictBool = False
    subjects: list[Subject] = Field(max_length=2)
    classroom_ids: list[StrictInt] = Field(default_factory=list, max_length=64)
    student_ids: list[StrictInt] = Field(default_factory=list, max_length=64)
    reason_code: Literal["start_pilot", "adjust_scope", "pause_pilot", "rollback"]


def _match(header: str | None) -> int:
    if header is None:
        raise HTTPException(428, "需要 If-Match 修订号")
    value = header.strip()
    if value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    if not value.isascii() or not value.isdecimal() or len(value) > 18:
        raise HTTPException(422, "无效的 If-Match 修订号")
    return int(value)


def _etag(response: Response, revision: int) -> None:
    response.headers["ETag"] = f'"{revision}"'


def _conflict():
    return HTTPException(409, "记录已更新，请刷新后重试")


def _not_found():
    return HTTPException(404, "记录不存在")


def _cursor_token(student_id: int, subject: str, position: datetime, row_id: int) -> str:
    payload = json.dumps([profiles.iso_utc(position), row_id], separators=(",", ":")).encode()
    secret = get_settings().jwt_secret_key.encode()
    signature = hmac.digest(secret, f"question-profile:{student_id}:{subject}:".encode() + payload, "sha256")[:16]
    return urlsafe_b64encode(signature + payload).decode().rstrip("=")


def _parse_cursor(cursor: str, student_id: int, subject: str) -> tuple[datetime, int]:
    try:
        raw = urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        timestamp, row_id = json.loads(raw[16:])
        position = profiles.naive_utc(datetime.fromisoformat(timestamp))
        if type(row_id) is not int or row_id < 1:
            raise ValueError
        if not hmac.compare_digest(cursor, _cursor_token(student_id, subject, position, row_id)):
            raise ValueError
        return position, row_id
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, "分页游标无效") from exc


@router.get("/me/preferences")
def get_preferences(response: Response, db: DbSession, student: CurrentStudent):
    pref = profiles.current_preference(db, student.id)
    data = profiles.preference_payload(pref, student, profiles.read_config(db))
    _etag(response, data["revision"])
    return data


@router.put("/me/preferences")
def put_preferences(payload: PreferenceUpdate, response: Response, db: DbSession, student: CurrentStudent,
                    if_match: IfMatch = None):
    expected = _match(if_match)
    profiles.begin_write(db)
    pref = profiles.current_preference(db, student.id)
    config = profiles.read_config(db)
    current_user = db.get(User, student.id, populate_existing=True)
    if current_user is None or current_user.role != UserRole.STUDENT or not current_user.is_active:
        raise _not_found()
    current = pref.revision if pref else 0
    mutation = "enable" if payload.record_enabled else "disable"
    enabled = bool(pref and pref.record_enabled)
    previous_notice = pref.notice_version if enabled else None
    notice = None
    if payload.record_enabled:
        notice = payload.notice_version or previous_notice or profiles.LEGACY_NOTICE_VERSION
    if payload.ai_enabled and (not payload.record_enabled or payload.notice_version != profiles.NOTICE_VERSION):
        raise HTTPException(422, "开启 AI 判断需要同意试行版说明并开启记录")
    changed = (payload.record_enabled, notice, payload.ai_enabled) != (
        enabled, previous_notice, bool(pref and pref.ai_enabled),
    )
    replayed = pref and pref.last_mutation == mutation and expected == current - 1 and not changed
    if expected != current and not replayed:
        raise _conflict()
    if payload.record_enabled and changed and not profiles.eligible_user(
        current_user, config, allow_all_students=notice == profiles.NOTICE_VERSION,
    ):
        # An existing participant can always withdraw AI permission.
        if not (enabled and notice == previous_notice and pref.ai_enabled and not payload.ai_enabled):
            raise HTTPException(409, "当前没有开放提问记录试点")
    if changed:
        if pref is None:
            pref = Preference(student_id=student.id, generation=0, revision=0, subject_cutoffs={})
            db.add(pref)
        pref.generation += 1
        pref.revision += 1
        pref.record_enabled = payload.record_enabled
        pref.ai_enabled = payload.ai_enabled
        pref.notice_version = notice
        pref.record_since = profiles.now_utc() if payload.record_enabled else None
        pref.last_mutation = mutation
        profiles.delete_feedback(db, student.id)
        db.commit()
        question_profile_collector.clear_retry_origins(student.id)
    data = profiles.preference_payload(pref, current_user, config)
    _etag(response, data["revision"])
    return data


def _visible_summary(db, student: User, subject: Subject, *, admin_id: int | None = None):
    pref = profiles.current_preference(db, student.id)
    config = profiles.read_config(db)
    evidence_snapshot = []
    data = profiles.summary(db, pref, student, config, subject, now=profiles.now_utc(), admin=admin_id is not None,
                            evidence_snapshot=evidence_snapshot)
    if data["status"] != "disabled" and not profiles.still_visible(
        db, pref, subject, config.revision, admin_id=admin_id, evidence_snapshot=evidence_snapshot,
    ):
        return profiles.summary(db, None, student, config, subject, now=profiles.now_utc(), admin=admin_id is not None)
    return data


@router.get("/me")
def get_summary(subject: Subject, db: DbSession, student: CurrentStudent):
    return _visible_summary(db, student, subject)


@router.put("/me/feedback")
def put_feedback(payload: ObservationFeedback, db: DbSession, student: CurrentStudent, if_match: IfMatch = None):
    expected = _match(if_match)
    profiles.begin_write(db)
    current_user = db.get(User, student.id, populate_existing=True)
    if current_user is None or current_user.role != UserRole.STUDENT or not current_user.is_active:
        raise _not_found()
    pref = profiles.current_preference(db, student.id)
    config = profiles.read_config(db)
    expiries = {}
    profiles.summary(db, pref, current_user, config, payload.subject, now=profiles.now_utc(),
                     observation_expiries=expiries)
    profiles.delete_feedback(db, student.id, payload.subject, current_ids=expiries)
    if payload.observation_id not in expiries:
        db.commit()
        raise _conflict()

    feedback = db.scalar(select(Feedback).where(
        Feedback.student_id == student.id, Feedback.subject == payload.subject,
        Feedback.observation_id == payload.observation_id,
    ))
    # Keep only a version on undo. A late retry must not restore a withdrawn vote.
    revision = feedback.revision if feedback else 0
    current = feedback.rating if feedback else None
    if expected != revision and not (expected == revision - 1 and current == payload.rating):
        raise _conflict()
    if current != payload.rating:
        revision += 1
        if feedback is None:
            feedback = Feedback(student_id=student.id, subject=payload.subject, observation_id=payload.observation_id)
            db.add(feedback)
        feedback.rating = payload.rating
        feedback.revision = revision
        feedback.expires_at = expiries[payload.observation_id]
    db.commit()
    return {"observation_id": payload.observation_id, "rating": payload.rating, "feedback_revision": revision}


@router.get("/me/evidence")
def get_evidence(subject: Subject, db: DbSession, student: CurrentStudent,
                 limit: Annotated[int, Query(ge=1, le=30)] = 10,
                 cursor: Annotated[str | None, Query(max_length=120)] = None):
    position = _parse_cursor(cursor, student.id, subject) if cursor else None
    pref = profiles.current_preference(db, student.id)
    config = profiles.read_config(db)
    empty = {"items": [], "next_cursor": None}
    if not profiles.can_read(pref, student, config, subject):
        return empty
    query = profiles.visible_query(pref, subject, profiles.now_utc()).where(
        Evidence.state == "ready",
    )
    if position:
        query = query.where(tuple_(Evidence.source_at, Evidence.id) < position)
    rows = db.scalars(query.order_by(Evidence.source_at.desc(), Evidence.id.desc()).limit(limit + 1)).all()
    data = {
        "items": [profiles.summarize_row(row) for row in rows[:limit]],
        "next_cursor": _cursor_token(student.id, subject, rows[limit - 1].source_at, rows[limit - 1].id)
        if len(rows) > limit else None,
    }
    if rows and not profiles.still_visible(db, pref, subject, config.revision):
        return empty
    return data


@router.patch("/me/evidence/{evidence_id}")
def correct_evidence(evidence_id: EvidenceId, payload: EvidenceCorrection, response: Response,
                     db: DbSession, student: CurrentStudent, if_match: IfMatch = None):
    expected = _match(if_match)
    if (payload.action == "correct") != (payload.reason_code is not None):
        raise HTTPException(422, "纠错需要原因，撤销无需原因")
    profiles.begin_write(db)
    row = _owned_evidence(db, student.id, evidence_id)
    pref = profiles.current_preference(db, student.id)
    config = profiles.read_config(db)
    current_user = db.get(User, student.id, populate_existing=True)
    if not current_user or not profiles.can_read(pref, current_user, config, row.subject):
        raise _not_found()
    active_id = db.scalar(profiles.visible_query(pref, row.subject, profiles.now_utc()).with_only_columns(Evidence.id)
                          .where(Evidence.id == evidence_id, Evidence.state == "ready"))
    if active_id is None:
        raise _not_found()
    reason = payload.reason_code
    if expected != row.revision and not (expected == row.revision - 1 and row.correction_code == reason):
        raise _conflict()
    if row.correction_code != reason:
        row.revision += 1
        row.correction_code = reason
        profiles.prune_feedback(db, pref, current_user, config, row.subject)
        db.commit()
    _etag(response, row.revision)
    return profiles.summarize_row(row)


def _owned_evidence(db, student_id: int, evidence_id: int):
    row = db.scalar(select(Evidence).where(
        Evidence.id == evidence_id, Evidence.student_id == student_id, Evidence.expires_at > profiles.now_utc(),
    ))
    if row is None:
        raise _not_found()
    return row


@router.delete("/me/evidence/{evidence_id}", status_code=204)
def delete_evidence(evidence_id: EvidenceId, db: DbSession, student: CurrentStudent, if_match: IfMatch = None):
    expected = _match(if_match)
    profiles.begin_write(db)
    row = _owned_evidence(db, student.id, evidence_id)
    if row.state == "suppressed" and expected in {row.revision, row.revision - 1}:
        return Response(status_code=204)
    if expected != row.revision:
        raise _conflict()
    db.execute(delete(Evidence).where(
        Evidence.student_id == student.id, Evidence.prior_hint_message_id == row.assistant_message_id,
    ))
    row.state = "suppressed"
    row.evidence_json = row.origin_ref = row.correction_code = row.problem_key = None
    row.origin_assistant_message_id = row.classroom_id_at_capture = None
    row.image_anchor = False
    row.attempts = 0
    row.problem_identity_kind = "unconfirmed"
    row.prior_hint_message_id = row.next_attempt_at = row.lease_until = row.lease_token = None
    row.revision += 1
    profiles.prune_feedback(db, profiles.current_preference(db, student.id), student, profiles.read_config(db),
                            row.subject)
    db.commit()
    return Response(status_code=204)


@router.delete("/me/evidence", status_code=204)
def delete_scope(db: DbSession, student: CurrentStudent, if_match: IfMatch = None,
                 subject: Subject | None = None, scope: Literal["all"] | None = None,
                 generation: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None):
    expected = _match(if_match)
    if (subject is None) == (scope is None):
        raise HTTPException(422, "必须指定一个学科或 scope=all")
    if (scope == "all") != (generation is not None):
        raise HTTPException(422, "全部删除需要当前世代")
    profiles.begin_write(db)
    pref = profiles.current_preference(db, student.id)
    current = pref.revision if pref else 0
    mutation = "delete_all" if scope else f"delete_{subject}"
    if (pref and pref.last_mutation == mutation and expected == current - 1
            and (scope is None or generation == pref.generation - 1)):
        return Response(status_code=204, headers={"ETag": f'"{current}"'})
    if expected != current or (scope and generation != (pref.generation if pref else 0)):
        raise _conflict()
    if pref is None:
        return Response(status_code=204, headers={"ETag": '"0"'})
    delete_query = delete(Evidence).where(Evidence.student_id == student.id)
    now = profiles.now_utc()
    if subject:
        delete_query = delete_query.where(Evidence.subject == subject)
        pref.subject_cutoffs = {**(pref.subject_cutoffs or {}), subject: profiles.iso_utc(now)}
    else:
        pref.generation += 1
        pref.record_since = now if pref.record_enabled else None
        pref.subject_cutoffs = {}
    pref.revision += 1
    pref.last_mutation = mutation
    db.execute(delete_query)
    profiles.delete_feedback(db, student.id, subject)
    db.commit()
    question_profile_collector.clear_retry_origins(student.id, subject)
    return Response(status_code=204, headers={"ETag": f'"{pref.revision}"'})


def _config_payload(config, *, metrics=None):
    return {
        "enabled": config.enabled, "all_students": config.all_students,
        "subjects": config.subjects, "classroom_ids": config.classroom_ids,
        "student_ids": config.student_ids, "revision": config.revision, "updated_at": profiles.iso_utc(config.changed_at),
        "worker": metrics,
    }


@router.get("/admin/status")
def admin_status(response: Response, db: DbSession, _admin: CurrentAdmin):
    config = profiles.read_config(db)
    _etag(response, config.revision)
    return _config_payload(config, metrics=question_profile_collector.status() if config.enabled else None)


@router.get("/admin/students/{student_id}")
def admin_summary(student_id: Annotated[int, Path(gt=0, le=2**63 - 1)], subject: Subject,
                  db: DbSession, admin: CurrentAdmin):
    student = db.get(User, student_id)
    if not admin.is_active or not student or student.role != UserRole.STUDENT:
        raise _not_found()
    return _visible_summary(db, student, subject, admin_id=admin.id)


@router.put("/admin/config")
def update_config(payload: ConfigUpdate, request: Request, response: Response, db: DbSession,
                  admin: CurrentAdmin, if_match: IfMatch = None):
    expected = _match(if_match)
    if db.get_bind().dialect.name != "sqlite":
        raise HTTPException(409, "当前部署未开放提问记录试点")
    profiles.begin_write(db)
    current = profiles.read_config(db)
    if expected != current.revision:
        raise _conflict()
    classrooms = sorted(set(payload.classroom_ids))
    users = sorted(set(payload.student_ids))
    subjects = list(dict.fromkeys(payload.subjects))
    if payload.enabled and (not subjects or not (payload.all_students or classrooms or users)):
        raise HTTPException(422, "开启试点需要明确的学科及参与范围")
    if payload.enabled and (
        (classrooms and set(db.scalars(select(Classroom.id).where(Classroom.id.in_(classrooms)))) != set(classrooms))
        or (users and set(db.scalars(select(User.id).where(User.id.in_(users), User.role == UserRole.STUDENT,
                                                         User.is_active.is_(True)))) != set(users))
    ):
        raise HTTPException(422, "参与范围无效")
    config = profiles.PilotConfig(enabled=payload.enabled, all_students=payload.all_students, subjects=subjects,
                                  classroom_ids=classrooms, student_ids=users, revision=current.revision + 1,
                                  changed_at=profiles.now_utc())
    profiles.record_config(db, config, admin.id)
    db.add(AuditLog(
        actor_id=admin.id, action="question_profile_config", target_type="system_config",
        target_id=profiles.CONFIG_KEY, ip_address=request.client.host if request.client else None,
        detail={"enabled": config.enabled, "all_students": config.all_students, "subjects": subjects,
                "classroom_count": len(classrooms),
                "student_count": len(users), "reason_code": payload.reason_code, "revision": config.revision},
    ))
    db.commit()
    question_profile_collector.clear_retry_origins()
    _etag(response, config.revision)
    return _config_payload(config)
