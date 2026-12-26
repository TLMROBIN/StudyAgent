"""Authorization, source visibility and bounded read-time aggregation for P1."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.orm import Session, aliased

from backend.models.conversation import Conversation, Message, MessageRole
from backend.models.question_profile import QuestionProfileEvidence as Evidence, QuestionProfilePreference as Preference
from backend.models.system_config import SystemConfig
from backend.models.user import User, UserRole
from backend.services.question_profile_rules import ACTIONS, EXTRACTOR_VERSION, RULEBOOK_VERSION, SCHEMA_VERSION, SUBJECTS, Label
from backend.time_utils import to_beijing

CONFIG_KEY = "question_profile_pilot"
NOTICE_VERSION = "question-profile-p1"
WINDOW = timedelta(days=28)
HALF_WINDOW = timedelta(days=14)
RETRY_RETENTION = timedelta(days=7)
MAX_SUMMARY_ROWS = 120
MIN_PILOT_AGGREGATE = 10
DELETION_STATES = ("suppressed",)
RESULT_STATES = ("ready", "abstained")
JOB_STATES = ("pending", "running")
CONTEXT_CORRECTIONS = {"wrong_context", "wrong_image_or_question"}
SOURCE_CORRECTIONS = {"wrong_source", "from_teacher_or_template", "from_assistant_option"}
REQUEST_PROVENANCES = {"student_typed_source_unknown", "self_explicit"}


def now_utc() -> datetime:
    # Normalize database comparisons to UTC, including SQLite's naive reads.
    return datetime.now(UTC).replace(tzinfo=None)


def naive_utc(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def retry_cutoff(now: datetime) -> datetime:
    return now - RETRY_RETENTION


def expired_retry_job(now: datetime):
    return and_(
        or_(Evidence.state == "failed", and_(Evidence.state.in_(JOB_STATES), Evidence.attempts > 0)),
        Evidence.created_at <= retry_cutoff(now),
    )


def iso_utc(value: datetime | None) -> str | None:
    return naive_utc(value).replace(tzinfo=UTC).isoformat() if value else None


class PilotConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    subjects: list[str] = Field(default_factory=lambda: list(SUBJECTS), max_length=2)
    classroom_ids: list[int] = Field(default_factory=list, max_length=64)
    student_ids: list[int] = Field(default_factory=list, max_length=64)
    revision: int = Field(default=0, ge=0)
    changed_at: datetime | None = None

    def includes(self, user_id: int, classroom_id: int | None, subject: str | None = None) -> bool:
        return bool(
            self.enabled and self.changed_at and self.subjects
            and (user_id in self.student_ids or classroom_id in self.classroom_ids)
            and (subject is None or subject in self.subjects)
        )


def read_config(db: Session) -> PilotConfig:
    row = db.get(SystemConfig, CONFIG_KEY, populate_existing=True)
    if row and not row.is_secret and db.get_bind().dialect.name == "sqlite":
        try:
            config = PilotConfig.model_validate_json(row.value)
            if set(config.subjects) <= set(SUBJECTS) and config.revision > 0 and config.changed_at:
                return config
        except ValidationError:
            pass
    return PilotConfig()


def begin_write(db: Session) -> None:
    if db.get_bind().dialect.name == "sqlite":
        # SQLite SELECTs do not start a DB transaction with the project's driver.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def eligible_user(user: User, config: PilotConfig, subject: str | None = None) -> bool:
    return (
        user.role == UserRole.STUDENT and user.is_active and user.graduated_at is None and not user.chat_banned
        and config.includes(user.id, user.classroom_id, subject)
    )


def current_preference(db: Session, student_id: int) -> Preference | None:
    return db.get(Preference, student_id, populate_existing=True)


def preference_payload(pref: Preference | None, user: User, config: PilotConfig) -> dict:
    available = eligible_user(user, config)
    return {
        "record_enabled": bool(pref and pref.record_enabled),
        "teacher_share_enabled": False,
        "history_enabled": False,
        "pilot_available": available,
        "available_subjects": config.subjects if available else [],
        "share_scope": [],
        "revision": pref.revision if pref else 0,
        "generation": pref.generation if pref else 0,
        "notice_version": NOTICE_VERSION,
        "updated_at": iso_utc(pref.updated_at) if pref else None,
    }


def cutoff(pref: Preference, subject: str) -> datetime:
    subject_cutoff = (pref.subject_cutoffs or {}).get(subject)
    values = [naive_utc(pref.record_since)] if pref.record_since else []
    if subject_cutoff:
        values.append(naive_utc(datetime.fromisoformat(subject_cutoff)))
    return max(values, default=datetime.min)


def source_exists():
    user_message = aliased(Message)
    assistant = aliased(Message)
    return (
        select(Conversation.id)
        .join(user_message, user_message.conversation_id == Conversation.id)
        .join(assistant, assistant.conversation_id == Conversation.id)
        .where(
            Conversation.id == Evidence.conversation_id, Conversation.student_id == Evidence.student_id,
            Conversation.deleted_by_student_at.is_(None),
            user_message.id == Evidence.user_message_id, user_message.role == MessageRole.USER,
            user_message.delivery_status == "completed",
            assistant.id == Evidence.assistant_message_id, assistant.role == MessageRole.ASSISTANT,
            assistant.delivery_status == "completed", assistant.turn_index == user_message.turn_index,
        )
        .correlate(Evidence).exists()
    )


def dependency_exists(*, uncorrected: bool = True):
    prior = aliased(Evidence)
    assistant = aliased(Message)
    question = aliased(Message)
    query = (select(prior.id).join(assistant, assistant.id == prior.assistant_message_id)
            .join(question, question.id == prior.user_message_id).where(
        prior.assistant_message_id == Evidence.prior_hint_message_id,
        prior.student_id == Evidence.student_id, prior.generation == Evidence.generation,
        prior.subject == Evidence.subject, prior.conversation_id == Evidence.conversation_id,
        prior.state.in_(RESULT_STATES), prior.expires_at > now_utc(),
        assistant.conversation_id == Evidence.conversation_id, assistant.role == MessageRole.ASSISTANT,
        assistant.delivery_status == "completed",
        question.conversation_id == Evidence.conversation_id, question.role == MessageRole.USER,
        question.delivery_status == "completed", question.turn_index == assistant.turn_index,
    ).correlate(Evidence))
    if uncorrected:
        query = query.where(prior.correction_code.is_(None))
    return query.exists()


def origin_exists():
    message = aliased(Message)
    return select(message.id).where(
        message.id == Evidence.origin_assistant_message_id,
        message.conversation_id == Evidence.conversation_id,
        message.role == MessageRole.ASSISTANT, message.delivery_status == "completed",
    ).correlate(Evidence).exists()


def visible_query(pref: Preference, subject: str, now: datetime):
    return select(Evidence).where(
        Evidence.student_id == pref.student_id,
        Evidence.subject == subject,
        Evidence.generation == pref.generation,
        Evidence.expires_at > now,
        Evidence.source_at >= max(now - WINDOW, cutoff(pref, subject)),
        source_exists(),
        or_(Evidence.prior_hint_message_id.is_(None), dependency_exists()),
        or_(Evidence.origin_assistant_message_id.is_(None), origin_exists()),
    )


def summarize_row(row: Evidence) -> dict:
    segments = (row.evidence_json or {}).get("segments", [])
    source = next((seg["provenance"] for seg in segments if seg["provenance"] == "assistant_option"),
                  segments[0]["provenance"] if segments else "unknown")
    if row.correction_code in SOURCE_CORRECTIONS:
        source = "student_disputed"
    labels = {
        label for seg in segments if seg["confidence_by_field"].get("labels") == "high"
        for label in seg["labels"] if label != Label.UNCLEAR
    }
    goals = {seg["request_goal"] for seg in segments if seg["confidence_by_field"].get("request_goal") == "high"}
    actions = [ACTIONS[label] for label in ACTIONS if label in labels]
    if "hint_to_continue" in goals and Label.PROCEDURE not in labels:
        actions.append("请求有限提示")
    if "check_attempt" in goals and Label.VERIFY not in labels:
        actions.append("请核对已说出的尝试")
    if "answer_requested" in goals:
        actions.append("请求结论")
    uptake = next((seg["uptake"] for seg in segments if seg["uptake"] != "unknown"), "unknown")
    if row.correction_code in CONTEXT_CORRECTIONS | {"wrong_action"}:
        actions = []
        uptake = "unknown"
    return {
        "id": row.id,
        "occurred_at": iso_utc(row.source_at),
        "task_label": "已识别题目" if row.problem_key and row.correction_code not in CONTEXT_CORRECTIONS else "题目关系待确认",
        "actions": actions,
        "source_status": source,
        "uptake_status": uptake,
        "revision": row.revision,
        "correction_code": row.correction_code,
        "can_undo_correction": row.correction_code is not None,
        "conversation_id": row.conversation_id,
        "user_message_id": row.user_message_id,
    }


def _task_votes(by_task: dict, label: Label, *, earliest: datetime, latest: datetime):
    """One observed request opportunity per task and action in each window."""
    votes = {}
    for key, rows in by_task.items():
        qualifying = []
        for row in rows:
            if not earliest <= naive_utc(row.source_at) < latest or row.correction_code:
                continue
            segments = (row.evidence_json or {}).get("segments", [])
            labeled = [segment for segment in segments if segment["confidence_by_field"].get("labels") == "high"
                       and segment["provenance"] in REQUEST_PROVENANCES]
            if labeled:
                qualifying.append((row, any(label in segment["labels"] for segment in labeled)))
        if qualifying:
            # For request labels only, another observed request form is a comparable opportunity.
            # A second form on the same task never creates another vote.
            positive = next(((row, supported) for row, supported in reversed(qualifying) if supported), None)
            votes[key] = positive or qualifying[-1]
    return votes


def summary(db: Session, pref: Preference | None, user: User, config: PilotConfig, subject: str, *, now: datetime) -> dict:
    result = {
        "status": "disabled", "window_days": WINDOW.days, "distinct_tasks": 0, "known_tasks": 0,
        "observations": [], "coverage_truncated": False, "updated_at": None,
        "records_may_be_incomplete": False,
    }
    if not pref or not pref.record_enabled or not eligible_user(user, config, subject):
        return result
    rows = db.scalars(visible_query(pref, subject, now)
                      .where(Evidence.state.not_in(DELETION_STATES), ~expired_retry_job(now))
                      .order_by(Evidence.source_at.desc(), Evidence.id.desc()).limit(MAX_SUMMARY_ROWS + 1)).all()
    result.update(status="no_evidence", records_may_be_incomplete=True)
    if not rows:
        return result
    result.update(
        status="collecting", updated_at=iso_utc(max(row.updated_at for row in rows)),
        coverage_truncated=len(rows) > MAX_SUMMARY_ROWS,
    )
    by_task: dict[str, list[Evidence]] = {}
    for row in rows[:MAX_SUMMARY_ROWS]:
        if (row.problem_key and row.state in RESULT_STATES and row.correction_code not in CONTEXT_CORRECTIONS
                and row.schema_version == SCHEMA_VERSION and row.rulebook_version == RULEBOOK_VERSION
                and row.extractor_version == EXTRACTOR_VERSION):
            by_task.setdefault(row.problem_key, []).append(row)
    result["distinct_tasks"] = len(by_task)
    if result["coverage_truncated"]:
        return result
    for label in ACTIONS:
        if label in {Label.COORDINATION, Label.UNCLEAR}:
            continue
        votes = _task_votes(by_task, label, earliest=now - WINDOW, latest=now)
        positives = [row for row, supported in votes.values() if supported]
        result["known_tasks"] = max(result["known_tasks"], len(votes))
        days = {to_beijing(row.source_at).date() for row, _ in votes.values()}
        if len(votes) < 3 or len(days) < 2 or len(positives) < 2 or len(votes) / len(by_task) < .6:
            continue
        recent = now - timedelta(days=7)
        if not any(naive_utc(row.source_at) >= recent for row in positives):
            continue
        if any(naive_utc(row.source_at) >= recent for row, supported in votes.values() if not supported):
            continue
        def weight(row):
            return 2 ** (-(now - naive_utc(row.source_at)).total_seconds() / HALF_WINDOW.total_seconds())

        if sum(map(weight, positives)) / sum(weight(row) for row, _ in votes.values()) < .70:
            continue
        observation = {
            "action": label.value, "description": f"近四周{subject}，{len(votes)}道可核对的题中，有{len(positives)}道出现过「{ACTIONS[label]}」。",
            "source_count": len(votes), "supporting_tasks": len(positives),
            "after_hint": True if all(row.prior_hint_message_id is not None for row in positives) else None,
            "evidence_ids": [row.id for row in positives[:2]],
        }
        if pref.record_since and now - cutoff(pref, subject) >= WINDOW:
            first = _task_votes(by_task, label, earliest=now - WINDOW, latest=now - HALF_WINDOW)
            last = _task_votes(by_task, label, earliest=now - HALF_WINDOW, latest=now)
            # Comparing repeated tasks or relying on a mix of uncertain sources overstates change.
            if len(first) >= 3 and len(last) >= 3 and not first.keys() & last.keys():
                def source_kinds(rows):
                    return {
                        (row.problem_identity_kind, tuple(seg["provenance"] for seg in row.evidence_json["segments"]))
                        for row, _ in rows.values()
                    }

                earlier_kinds = source_kinds(first)
                if len(earlier_kinds) == 1 and earlier_kinds == source_kinds(last):
                    observation["comparison"] = {
                        "previous": {"known_tasks": len(first), "supporting_tasks": sum(v for _, v in first.values())},
                        "recent": {"known_tasks": len(last), "supporting_tasks": sum(v for _, v in last.values())},
                    }
        result["observations"].append(observation)
    if result["observations"]:
        result["status"] = "ready"
    return result


def purge_expired(db: Session, now: datetime) -> None:
    missing_owner = ~select(Preference.student_id).where(
        Preference.student_id == Evidence.student_id,
        select(User.id).where(User.id == Preference.student_id).exists(),
    ).correlate(Evidence).exists()
    stale_rows = select(Evidence.id).where(or_(
        Evidence.expires_at <= now,
        expired_retry_job(now),
        missing_owner,
        ~source_exists(),
        and_(Evidence.prior_hint_message_id.is_not(None), ~dependency_exists(uncorrected=False)),
        and_(Evidence.origin_assistant_message_id.is_not(None), ~origin_exists()),
    )).limit(100)
    db.execute(delete(Evidence).where(Evidence.id.in_(stale_rows)).execution_options(synchronize_session=False))
    db.execute(delete(Preference).where(
        ~select(User.id).where(User.id == Preference.student_id).correlate(Preference).exists()
    ))


def record_config(db: Session, config: PilotConfig, user_id: int) -> None:
    row = db.get(SystemConfig, CONFIG_KEY)
    if row is None:
        row = SystemConfig(key=CONFIG_KEY)
        db.add(row)
    row.value = config.model_dump_json()
    row.is_secret = False
    row.updated_by = user_id
