"""Authorization, source visibility and bounded read-time aggregation for question profiles."""
import hmac
import json
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session, aliased

from backend.config import get_settings
from backend.models.conversation import Conversation, Message, MessageRole
from backend.models.question_profile import (
    QuestionProfileEvidence as Evidence,
    QuestionProfileFeedback as Feedback,
    QuestionProfilePreference as Preference,
)
from backend.models.system_config import SystemConfig
from backend.models.user import User, UserRole
from backend.services.question_profile_rules import (
    ACTIONS, EXTRACTOR_VERSION, QUOTED, RULEBOOK_VERSION, SCHEMA_VERSION, SUBJECTS, Label,
)
from backend.time_utils import to_beijing

CONFIG_KEY = "question_profile_pilot"
LEGACY_NOTICE_VERSION = "question-profile-p1"
NOTICE_VERSION = "question-profile-trial-v2"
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
REPRESENTED_DIALOGUE = (
    r"^\s*(?:(?:题干|原题|材料|题目要求|题目问|课堂模板|老师原话|按模板)\s*[：:]"
    r"|(?:老师|教师|同学|助教|AI)(?:刚才|之前)?(?:说|问|要求|让|给的))"
)
HELP_GOALS = {
    "hint_to_continue": "请求有限提示",
    "check_attempt": "请核对已说出的尝试",
    "answer_requested": "请求结论",
    "explain_concept": "请求解释概念或原理",
}
PROFILE_ACTIONS = {label: text for label, text in ACTIONS.items() if label not in {Label.COORDINATION, Label.UNCLEAR}}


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
    all_students: bool = False
    subjects: list[str] = Field(default_factory=lambda: list(SUBJECTS), max_length=2)
    classroom_ids: list[int] = Field(default_factory=list, max_length=64)
    student_ids: list[int] = Field(default_factory=list, max_length=64)
    revision: int = Field(default=0, ge=0)
    changed_at: datetime | None = None

    def includes(self, user_id: int, classroom_id: int | None, subject: str | None = None,
                 *, allow_all_students: bool = True) -> bool:
        return bool(
            self.enabled and self.changed_at and self.subjects
            and ((allow_all_students and self.all_students) or user_id in self.student_ids
                 or classroom_id in self.classroom_ids)
            and (subject is None or subject in self.subjects)
        )


def read_config(db: Session) -> PilotConfig:
    if db.get_bind().dialect.name != "sqlite":
        return PilotConfig()
    return _parse_config(db.get(SystemConfig, CONFIG_KEY, populate_existing=True))


def _parse_config(row: SystemConfig | None) -> PilotConfig:
    if row and not row.is_secret:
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


def eligible_user(user: User, config: PilotConfig, subject: str | None = None,
                  *, allow_all_students: bool = True) -> bool:
    return (
        user.role == UserRole.STUDENT and user.is_active and user.graduated_at is None and not user.chat_banned
        and config.includes(user.id, user.classroom_id, subject, allow_all_students=allow_all_students)
    )


def can_read(pref: Preference | None, user: User, config: PilotConfig, subject: str, *, admin: bool = False) -> bool:
    if not pref or not pref.record_enabled or pref.student_id != user.id:
        return False
    if pref.notice_version == NOTICE_VERSION:
        return eligible_user(user, config, subject)
    return (not admin and pref.notice_version == LEGACY_NOTICE_VERSION
            and eligible_user(user, config, subject, allow_all_students=False))


def current_preference(db: Session, student_id: int) -> Preference | None:
    return db.get(Preference, student_id, populate_existing=True)


def preference_payload(pref: Preference | None, user: User, config: PilotConfig) -> dict:
    available = eligible_user(user, config)
    return {
        "record_enabled": bool(pref and pref.record_enabled),
        "ai_enabled": bool(pref and pref.record_enabled and pref.notice_version == NOTICE_VERSION and pref.ai_enabled),
        "teacher_share_enabled": False,
        "history_enabled": False,
        "pilot_available": available,
        "available_subjects": config.subjects if available else [],
        "share_scope": [],
        "revision": pref.revision if pref else 0,
        "generation": pref.generation if pref else 0,
        "notice_version": pref.notice_version if pref and pref.record_enabled else NOTICE_VERSION,
        "updated_at": iso_utc(pref.updated_at) if pref else None,
    }


def still_visible(db: Session, pref: Preference, subject: str, config_revision: int, *, admin_id: int | None = None,
                  evidence_snapshot: list[tuple[int, int]] | None = None) -> bool:
    # The final permission and evidence checks must use the same SQLite snapshot.
    query = (
        select(User, Preference, SystemConfig)
        .join(Preference, Preference.student_id == User.id)
        .join(SystemConfig, SystemConfig.key == CONFIG_KEY)
        .where(User.id == pref.student_id, Preference.revision == pref.revision)
    )
    if admin_id is not None:
        admin = aliased(User)
        query = query.where(select(admin.id).where(
            admin.id == admin_id, admin.is_active.is_(True), admin.role == UserRole.ADMIN,
        ).exists())
    if evidence_snapshot is not None:
        rows = _summary_query(pref, subject, now_utc()).with_only_columns(Evidence.id, Evidence.revision).subquery()
        signatures = select(func.json_group_array(func.json_array(rows.c.id, rows.c.revision))).scalar_subquery()
        query = query.add_columns(signatures)
    current = db.execute(query.execution_options(populate_existing=True)).one_or_none()
    if current is None:
        return False
    user, latest_pref, config_row, *signatures = current
    config = _parse_config(config_row)
    if evidence_snapshot is not None and json.loads(signatures[0]) != [list(pair) for pair in evidence_snapshot]:
        return False
    return (config.revision == config_revision
            and can_read(latest_pref, user, config, subject, admin=admin_id is not None))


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
    for goal in ("answer_requested", "explain_concept"):
        if goal in goals:
            actions.append(HELP_GOALS[goal])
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


def _request_forms(row: Evidence) -> tuple[set, set]:
    labels, goals = set(), set()
    for segment in (row.evidence_json or {}).get("segments", []):
        if segment["provenance"] not in REQUEST_PROVENANCES:
            continue
        confidence = segment["confidence_by_field"]
        if confidence.get("labels") == "high":
            labels.update(segment["labels"])
        if confidence.get("request_goal") == "high" and segment["request_goal"] in HELP_GOALS:
            goals.add(segment["request_goal"])
    return labels, goals if len(goals) == 1 else set()


def _votes(by_unit, action, *, earliest: datetime, latest: datetime, conversation: bool = False):
    """Count a single reliable opportunity per task or conversation."""
    votes = {}
    for key, rows in by_unit.items():
        for row, labels, goals in rows if conversation else reversed(rows):
            if not earliest <= naive_utc(row.source_at) < latest:
                continue
            forms = goals if action in HELP_GOALS else labels
            if forms:
                # Any confirmed occurrence supports the observation once in this unit.
                votes.setdefault(key, (row, False))
                if action in forms:
                    votes[key] = (row, True)
                    break
    return votes


def _comparison(first, last):
    if len(first) < 3 or len(last) < 3 or first.keys() & last.keys():
        return None

    def source_kinds(votes):
        return {
            (row.problem_identity_kind, tuple(seg["provenance"] for seg in row.evidence_json["segments"]))
            for row, _ in votes.values()
        }

    earlier_kinds = source_kinds(first)
    if len(earlier_kinds) == 1 and earlier_kinds == source_kinds(last):
        return {
            "previous": {"known_tasks": len(first), "supporting_tasks": sum(v for _, v in first.values())},
            "recent": {"known_tasks": len(last), "supporting_tasks": sum(v for _, v in last.values())},
        }
    return None


def _observations(by_unit, pref, config, subject, now, *, trial: bool, conversation: bool, admin: bool,
                  truncated: bool = False):
    known = 0
    observations = []
    actions = PROFILE_ACTIONS | HELP_GOALS if trial else PROFILE_ACTIONS
    recent = now - timedelta(days=7)
    for action, text in actions.items():
        votes = _votes(by_unit, action, earliest=now - WINDOW, latest=now, conversation=conversation)
        positives = [row for row, supported in votes.values() if supported]
        known = max(known, len(votes))
        days = {to_beijing(row.source_at).date() for row, _ in votes.values()}
        if len(votes) < 3 or len(days) < 2 or len(positives) < 2 or len(votes) / len(by_unit) < .6:
            continue
        latest_positive = max(naive_utc(row.source_at) for row in positives)
        if latest_positive < recent:
            continue
        if any(naive_utc(row.source_at) >= recent for row, supported in votes.values() if not supported):
            continue

        def weight(row):
            return 2 ** (-(now - naive_utc(row.source_at)).total_seconds() / HALF_WINDOW.total_seconds())

        if sum(map(weight, positives)) / sum(weight(row) for row, _ in votes.values()) < .70:
            continue
        period = f"近四周最近{MAX_SUMMARY_ROWS}条记录中，{subject}" if truncated else f"近四周{subject}"
        unit, noun = ("次", "对话") if conversation else ("道", "题")
        observation = {
            "action": str(action),
            "description": f"{period}，{len(votes)}{unit}可核对的{noun}中，有{len(positives)}{unit}出现过「{text}」。",
            "source_count": len(votes), "supporting_tasks": len(positives),
            "after_hint": True if not conversation and all(row.prior_hint_message_id is not None for row in positives)
            else None,
        }
        if conversation:
            observation["unit"] = "conversation"
        if not conversation and pref.record_since and now - cutoff(pref, subject) >= WINDOW:
            first = _votes(by_unit, action, earliest=now - WINDOW, latest=now - HALF_WINDOW)
            last = _votes(by_unit, action, earliest=now - HALF_WINDOW, latest=now)
            if comparison := _comparison(first, last):
                observation["comparison"] = comparison
        if not admin:
            payload = json.dumps([
                pref.student_id, pref.generation, config.revision, subject, observation,
                sorted((row.id, row.revision, supported) for row, supported in votes.values()),
            ], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            observation["observation_id"] = hmac.digest(
                get_settings().jwt_secret_key.encode(), b"question-profile-observation:" + payload, "sha256",
            ).hex()
            observation["evidence_ids"] = [row.id for row in positives[:2]]
        expires = min(latest_positive + timedelta(days=7), *(naive_utc(row.expires_at) for row, _ in votes.values()))
        observations.append((observation, expires))
    return known, observations


def _summary_query(pref: Preference, subject: str, now: datetime):
    return (visible_query(pref, subject, now)
            .where(Evidence.state.not_in(DELETION_STATES), ~expired_retry_job(now))
            .order_by(Evidence.source_at.desc(), Evidence.id.desc()).limit(MAX_SUMMARY_ROWS + 1))


def summary(db: Session, pref: Preference | None, user: User, config: PilotConfig, subject: str, *, now: datetime,
            admin: bool = False, observation_expiries: dict | None = None,
            evidence_snapshot: list[tuple[int, int]] | None = None) -> dict:
    result = {
        "status": "disabled", "window_days": WINDOW.days, "distinct_tasks": 0, "known_tasks": 0,
        "distinct_conversations": 0, "known_conversations": 0,
        "observations": [], "coverage_truncated": False, "updated_at": None,
        "records_may_be_incomplete": False,
    }
    if not can_read(pref, user, config, subject, admin=admin):
        return result
    rows = db.scalars(_summary_query(pref, subject, now)).all()
    if evidence_snapshot is not None:
        evidence_snapshot.extend((row.id, row.revision) for row in rows)
    result.update(status="no_evidence", records_may_be_incomplete=True)
    if not rows:
        return result
    result.update(
        status="collecting", updated_at=iso_utc(max(naive_utc(row.updated_at) for row in rows)),
        coverage_truncated=len(rows) > MAX_SUMMARY_ROWS,
    )
    trial = pref.notice_version == NOTICE_VERSION
    by_task, natural = {}, []
    task_conversations = set()
    for row in rows[:MAX_SUMMARY_ROWS]:
        if (row.state not in RESULT_STATES or row.schema_version != SCHEMA_VERSION
                or row.rulebook_version != RULEBOOK_VERSION or row.extractor_version != EXTRACTOR_VERSION):
            continue
        if row.problem_key:
            task_conversations.add(row.conversation_id)
            if row.correction_code not in CONTEXT_CORRECTIONS:
                by_task.setdefault(row.problem_key, [])
                if not row.correction_code:
                    by_task[row.problem_key].append((row, *_request_forms(row)))
        elif trial and not (row.correction_code or row.image_anchor or row.origin_ref
                            or row.origin_assistant_message_id or row.prior_hint_message_id):
            labels, goals = _request_forms(row)
            labels.intersection_update(PROFILE_ACTIONS)
            if labels or goals:
                natural.append((row, labels, goals))

    by_conversation = {}
    if natural:
        plain_messages = {
            message_id for message_id, assets in db.execute(select(Message.id, Message.assets).where(
                Message.id.in_([row.user_message_id for row, _, _ in natural]), ~Message.attachment.has(),
                ~Message.content.regexp_match(REPRESENTED_DIALOGUE), ~Message.content.regexp_match(QUOTED.pattern),
            )) if not assets
        }
        for row, labels, goals in natural:
            if row.conversation_id not in task_conversations and row.user_message_id in plain_messages:
                by_conversation.setdefault(row.conversation_id, []).append((row, labels, goals))
    result.update(distinct_tasks=len(by_task), distinct_conversations=len(by_conversation))
    truncated = result["coverage_truncated"]
    if truncated and not trial:
        return result

    known_tasks, task_observations = (0, []) if truncated else _observations(
        by_task, pref, config, subject, now, trial=trial, conversation=False, admin=admin,
    )
    known_conversations, conversation_observations = _observations(
        by_conversation, pref, config, subject, now, trial=trial, conversation=True, admin=admin, truncated=truncated,
    )
    result.update(known_tasks=known_tasks, known_conversations=known_conversations)
    observations = task_observations + conversation_observations
    if observations and not admin:
        ids = [observation["observation_id"] for observation, _ in observations]
        ratings = {item.observation_id: item for item in db.scalars(select(Feedback).where(
            Feedback.student_id == pref.student_id, Feedback.subject == subject,
            Feedback.observation_id.in_(ids), Feedback.expires_at > now,
        ))}
        for observation, expires in observations:
            observation_id = observation["observation_id"]
            feedback = ratings.get(observation_id)
            observation["rating"] = feedback.rating if feedback else None
            observation["feedback_revision"] = feedback.revision if feedback else 0
            if observation_expiries is not None:
                observation_expiries[observation_id] = expires
    if observations:
        result.update(status="ready", observations=[observation for observation, _ in observations])
    return result


def delete_feedback(db: Session, student_id: int, subject: str | None = None, *, current_ids=()) -> None:
    query = delete(Feedback).where(Feedback.student_id == student_id)
    if subject:
        query = query.where(Feedback.subject == subject)
    if current_ids:
        query = query.where(Feedback.observation_id.not_in(current_ids))
    db.execute(query)


def prune_feedback(db: Session, pref: Preference | None, user: User, config: PilotConfig, subject: str) -> None:
    if db.scalar(select(Feedback.observation_id).where(
        Feedback.student_id == user.id, Feedback.subject == subject,
    ).limit(1)) is None:
        return
    db.flush()
    current = summary(db, pref, user, config, subject, now=now_utc())
    delete_feedback(db, user.id, subject, current_ids=[row["observation_id"] for row in current["observations"]])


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
    db.execute(delete(Feedback).where(or_(
        Feedback.expires_at <= now,
        ~select(Preference.student_id).where(
            Preference.student_id == Feedback.student_id,
            select(User.id).where(User.id == Preference.student_id).correlate(Preference).exists(),
        ).correlate(Feedback).exists(),
    )))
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
