"""Best-effort pointer queue for formally completed ordinary chat turns."""
import asyncio
from collections import Counter, OrderedDict, deque
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Lock
import json
from time import monotonic
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from backend.config import get_settings
from backend.database import SQLITE_BUSY_TIMEOUT_MS, SessionLocal
from backend.models.conversation import Conversation, Message, MessageRole
from backend.models.question_profile import QuestionProfileEvidence as Evidence, QuestionProfilePreference as Preference
from backend.models.system_config import SystemConfig
from backend.models.user import User, UserRole
from backend.services import question_profile_ai as help_ai
from backend.services import question_profile_rules as rules
from backend.services import question_profile_service as profiles
from backend.services.socratic_service import socratic_service

QUEUE_CAPACITY = 128
SNAPSHOT_TTL = 5
SNAPSHOT_PERIOD = 2
PILOT_LIMIT = 5000
LEASE = timedelta(seconds=60)
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class CompletedTurn:
    student_id: int
    conversation_id: int
    user_message_id: int
    assistant_message_id: int
    subject: str
    classroom_id: int | None
    started_at: datetime
    source_at: datetime
    generation: int
    config_revision: int
    image_anchor: bool = False
    origin: tuple[int, int] | None = None


@dataclass(frozen=True)
class RetryOrigin:
    student_id: int
    subject: str
    classroom_id: int | None
    generation: int
    config_revision: int
    started_at: datetime
    conversation_id: int
    user_message_id: int
    origin: tuple[int, int]
    expires: float


@dataclass(frozen=True)
class RuleJob:
    evidence_id: int
    lease_token: str
    revision: int
    text: str
    reply: str
    context: rules.Context
    problem_key: str | None
    prior_hint_id: int | None
    prior_revision: int | None
    source_at: datetime


@contextmanager
def _write_session(factory):
    with factory() as db:
        connection = db.connection()
        connection.exec_driver_sql("PRAGMA busy_timeout=100")
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            yield db
            db.flush()
            connection.exec_driver_sql(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            db.commit()
        except BaseException:
            connection.exec_driver_sql(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            db.rollback()
            raise


def _sources(db, row):
    conversation = db.get(Conversation, row.conversation_id)
    question = db.get(Message, row.user_message_id)
    reply = db.get(Message, row.assistant_message_id)
    if (conversation is None or conversation.student_id != row.student_id or conversation.deleted_by_student_at is not None
            or question is None or question.conversation_id != conversation.id or question.role != MessageRole.USER
            or reply is None or reply.conversation_id != conversation.id or reply.role != MessageRole.ASSISTANT
            or question.delivery_status != "completed" or reply.delivery_status != "completed"
            or reply.turn_index != question.turn_index or reply.id <= question.id):
        return None
    return question, reply


def _authorized(db, row, classroom_id, at):
    config = profiles.read_config(db)
    user = db.get(User, row.student_id)
    pref = db.get(Preference, row.student_id)
    return (
        config.revision == row.config_revision and config.changed_at is not None
        and user is not None and user.classroom_id == classroom_id
        and profiles.can_read(pref, user, config, row.subject)
        and pref.generation == row.generation and pref.record_since is not None
        and profiles.naive_utc(at) >= max(profiles.cutoff(pref, row.subject), profiles.naive_utc(config.changed_at))
    )


def _previous_completed_assistant(db, question):
    return db.scalar(select(Message).where(
        Message.conversation_id == question.conversation_id,
        Message.role == MessageRole.ASSISTANT, Message.delivery_status == "completed", Message.id < question.id,
    ).order_by(Message.id.desc()).limit(1))


def _role_assistant(message):
    return bool(message and (message.agent_role_revision_id or message.agent_role_snapshot))


def _verified_origin(db, question, origin, *, previous=None):
    if not origin:
        return None
    origin_id, option_index = origin
    source = db.get(Message, origin_id)
    if (source is None or source.role != MessageRole.ASSISTANT or source.delivery_status != "completed"
            or source.conversation_id != question.conversation_id or source.turn_index >= question.turn_index
            or source.id >= question.id):
        return None
    newest = previous or _previous_completed_assistant(db, question)
    options = source.suggested_replies or []
    if (not newest or newest.id != source.id or not 0 <= option_index < len(options) or not isinstance(options[option_index], str)
            or options[option_index].strip() != question.content.strip()):
        return None
    return {"assistant_message_id": source.id, "option_index": option_index}


def _trial_consent(pref, generation, at):
    if (pref is None or pref.notice_version != profiles.NOTICE_VERSION
            or not pref.record_enabled or pref.ai_enabled is not True
            or pref.generation != generation or pref.updated_at is None
            or profiles.naive_utc(at) < profiles.naive_utc(pref.updated_at)):
        return None
    return f"{pref.generation}:{pref.revision}:{pref.updated_at.isoformat()}"


def register(factory, pointer: CompletedTurn) -> bool:
    if pointer.source_at <= profiles.retry_cutoff(profiles.now_utc()):
        return False
    with _write_session(factory) as db:
        now = profiles.now_utc()
        if not _authorized(db, pointer, pointer.classroom_id, pointer.started_at):
            return False
        sources = _sources(db, pointer)
        if not sources or db.scalar(select(Evidence.id).where(Evidence.user_message_id == pointer.user_message_id)) is not None:
            return False
        question, reply = sources
        if _role_assistant(reply):
            return False
        # A repeated pointer must not recreate purged metadata using a newer timestamp.
        if profiles.naive_utc(reply.created_at) <= profiles.retry_cutoff(now):
            return False
        if not _authorized(db, pointer, pointer.classroom_id, question.created_at):
            return False
        previous = _previous_completed_assistant(db, question)
        verified = _verified_origin(db, question, pointer.origin, previous=previous)
        if _role_assistant(previous) and (verified or not socratic_service.starts_new_task(question.content)):
            return False
        consent = _trial_consent(db.get(Preference, pointer.student_id), pointer.generation,
                                 min(profiles.naive_utc(pointer.started_at), profiles.naive_utc(question.created_at)))
        db.add(Evidence(
            student_id=pointer.student_id, conversation_id=pointer.conversation_id,
            user_message_id=pointer.user_message_id, assistant_message_id=pointer.assistant_message_id,
            classroom_id_at_capture=pointer.classroom_id, subject=pointer.subject,
            generation=pointer.generation, config_revision=pointer.config_revision,
            source_at=pointer.source_at, expires_at=pointer.source_at + profiles.WINDOW,
            created_at=now,
            origin_ref=verified or ({"unverified": True} if pointer.origin else None),
            origin_assistant_message_id=verified["assistant_message_id"] if verified else None,
            image_anchor=pointer.image_anchor, next_attempt_at=pointer.source_at,
            evidence_json={"trial_consent": consent} if consent else None,
            schema_version=rules.SCHEMA_VERSION, rulebook_version=rules.RULEBOOK_VERSION,
            extractor_version=rules.EXTRACTOR_VERSION,
        ))
    return True


def _problem_key(row, question):
    stem, _ = rules.problem_parts(question.content)
    if not stem or question.attachment is not None:
        return None
    return sha256(f"{row.student_id}\0{row.subject}\0{rules.normalize_problem(stem)}".encode()).hexdigest()


def _verified_image_task(row, question):
    attachment = question.attachment
    if not row.image_anchor or not attachment or attachment.owner_student_id != row.student_id:
        return ""
    if (attachment.ocr_confidence or 0) < .92 or not attachment.understanding_json or len(attachment.understanding_json) > 64000:
        return ""
    try:
        data = json.loads(attachment.understanding_json)
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    recorded = data.get("_chat_context")
    if (not isinstance(recorded, dict) or recorded.get("confidence") != "high"
            or recorded.get("uncertainties") or data.get("uncertainties")
            or data.get("quality_issues") or recorded.get("task_status") not in ("ready", None)):
        return ""
    question_text = data.get("question_text")
    return question_text if isinstance(question_text, str) and 0 < len(question_text) <= 1500 else ""


def _previous_hint(db, row, question, problem_key):
    if not problem_key:
        return None, None, None
    question_at = profiles.naive_utc(question.created_at)
    prior_rows = db.scalars(select(Evidence).where(
        Evidence.student_id == row.student_id, Evidence.subject == row.subject,
        Evidence.conversation_id == row.conversation_id, Evidence.generation == row.generation,
        Evidence.user_message_id < question.id,
        Evidence.source_at >= question_at - timedelta(hours=48),
        Evidence.source_at < question_at,
        Evidence.expires_at > profiles.now_utc(),
        Evidence.state.in_(profiles.RESULT_STATES),
    ).order_by(Evidence.user_message_id.desc()).limit(2)).all()
    for prior in prior_rows:
        if prior.problem_key != problem_key or prior.correction_code:
            break
        sources = _sources(db, prior)
        if sources:
            distance = question.turn_index - sources[1].turn_index
            if distance not in {1, 2}:
                break
            intervening = db.scalars(select(Message).where(
                Message.conversation_id == question.conversation_id,
                Message.role == MessageRole.ASSISTANT, Message.delivery_status == "completed",
                Message.id >= sources[1].id, Message.id < question.id,
            ))
            if any(_role_assistant(message) for message in intervening):
                break
            visible_reply = rules.evidenced_reply(sources[1].content)
            if rules.visible_support(visible_reply) in {"cue", "partial_scaffold", "guided_steps"}:
                return prior, sources[1], distance
    return None, None, None


def _first_turn(db, question):
    return question.turn_index in {0, 1} and db.scalar(select(Message.id).where(
        Message.conversation_id == question.conversation_id, Message.id < question.id,
    ).limit(1)) is None


def claim(factory) -> RuleJob | None:
    now = profiles.now_utc()
    due = or_(
        and_(Evidence.state == "pending", Evidence.next_attempt_at <= now),
        and_(Evidence.state == "running", Evidence.lease_until <= now),
    )
    with factory() as reader:
        candidate = reader.scalar(select(Evidence.id).where(due).order_by(Evidence.id).limit(1))
    if candidate is None:
        return None
    with _write_session(factory) as db:
        row = db.scalar(select(Evidence).where(Evidence.id == candidate, due))
        if row is None:
            return None
        now = profiles.now_utc()
        if row.attempts > 0 and profiles.naive_utc(row.created_at) <= profiles.retry_cutoff(now):
            db.delete(row)
            return None
        sources = _sources(db, row)
        if (row.attempts >= MAX_ATTEMPTS or profiles.naive_utc(row.expires_at) <= now
                or not sources or not _authorized(db, row, row.classroom_id_at_capture, sources[0].created_at)):
            row.state = "failed"
            row.lease_until = row.lease_token = row.evidence_json = None
            return None
        question, reply = sources
        has_image = question.attachment is not None
        origin_ref = row.origin_ref
        verified = origin_ref and row.origin_assistant_message_id is not None and _verified_origin(
            db, question, (row.origin_assistant_message_id, origin_ref["option_index"]),
        )
        if row.origin_assistant_message_id is not None and not verified:
            row.origin_ref = {"unverified": True}
            row.origin_assistant_message_id = None
        key = _problem_key(row, question)
        prior, hint, distance = _previous_hint(db, row, question, key)
        row.state = "running"
        row.attempts += 1
        row.lease_token = uuid4().hex
        row.lease_until = now + LEASE
        image_task = _verified_image_task(row, question)
        context = rules.prepare_context(question.content, rules.Context(
            subject=row.subject,
            provenance="assistant_option" if verified else "student_typed_source_unknown",
            has_image=has_image,
            task_text=image_task,
            task_source="verified_image" if image_task else "original_problem",
            support_dependency="no_visible_help" if _first_turn(db, question) else "unknown",
            prior_hint=rules.evidenced_reply(hint.content) if hint else "",
            same_task=prior is not None,
            elapsed=profiles.naive_utc(question.created_at) - profiles.naive_utc(prior.source_at) if prior else None,
            prior_qualified_turns=distance,
        ))
        return RuleJob(row.id, row.lease_token, row.revision, question.content, rules.evidenced_reply(reply.content),
                       context, key, hint.id if hint else None, prior.revision if prior else None, row.source_at)


def _current_lease(row: Evidence | None, job: RuleJob, now: datetime) -> bool:
    return (
        row is not None and row.state == "running" and row.lease_token == job.lease_token
        and row.revision == job.revision and row.lease_until is not None
        and profiles.naive_utc(row.lease_until) > now
    )


def _trial_permission(db, row, question) -> str | None:
    receipt = _trial_consent(profiles.current_preference(db, row.student_id), row.generation, question.created_at)
    if not receipt or receipt != (row.evidence_json or {}).get("trial_consent"):
        return None
    student = db.get(User, row.student_id)
    if not student or not help_ai.school_text(question.content, (student.full_name, student.username, student.student_no)):
        return None
    return receipt


def _ai_permission(db, row, question, ai: help_ai.HelpGoalAI) -> str | None:
    if (row.attempts != 1 or row.correction_code or row.image_anchor or row.origin_ref
            or question.attachment is not None or question.assets or question.agent_role_snapshot
            or profiles.naive_utc(question.created_at) < profiles.naive_utc(ai.enabled_since)
            or question.conversation.subject != row.subject or not _first_turn(db, question)):
        return None
    try:
        permission = ai.authorize(db, row, question)
    except Exception:
        return None
    return permission if isinstance(permission, str) and permission else None


def _still_allowed_ai(db, job: RuleJob, permission: str, ai: help_ai.HelpGoalAI) -> bool:
    if db.get_bind().dialect.name != "sqlite":
        return False
    now = profiles.now_utc()
    question = aliased(Message)
    reply = aliased(Message)
    earlier = aliased(Message)
    # Recheck lease, active evidence, pilot config and consent in one SQLite snapshot.
    current = db.execute(
        select(Evidence, Conversation, question, reply, User, Preference, SystemConfig)
        .join(Conversation, Conversation.id == Evidence.conversation_id)
        .join(question, question.id == Evidence.user_message_id)
        .join(reply, reply.id == Evidence.assistant_message_id)
        .join(User, User.id == Evidence.student_id)
        .join(Preference, Preference.student_id == Evidence.student_id)
        .join(SystemConfig, SystemConfig.key == profiles.CONFIG_KEY)
        .where(
            Evidence.id == job.evidence_id,
            Evidence.state == "running",
            Evidence.lease_token == job.lease_token,
            Evidence.revision == job.revision,
            Evidence.attempts == 1,
            Evidence.correction_code.is_(None),
            Evidence.image_anchor.is_(False),
            Conversation.student_id == Evidence.student_id,
            Conversation.deleted_by_student_at.is_(None),
            Conversation.subject == Evidence.subject,
            question.conversation_id == Conversation.id,
            question.role == MessageRole.USER,
            question.delivery_status == "completed",
            question.content == job.text,
            question.turn_index.in_((0, 1)),
            ~question.attachment.has(),
            ~select(earlier.id).where(
                earlier.conversation_id == Conversation.id, earlier.id < question.id,
            ).exists(),
            reply.conversation_id == Conversation.id,
            reply.role == MessageRole.ASSISTANT,
            reply.delivery_status == "completed",
            reply.turn_index == question.turn_index,
            reply.id > question.id,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if current is None:
        return False
    row, _conversation, msg, _reply, user, pref, config_row = current
    config = profiles._parse_config(config_row)
    if (not _current_lease(row, job, now)
            or profiles.naive_utc(row.expires_at) <= now
            or profiles.naive_utc(row.created_at) <= profiles.retry_cutoff(now)
            or row.origin_ref or msg.assets or msg.agent_role_snapshot
            or profiles.naive_utc(msg.created_at) < profiles.naive_utc(ai.enabled_since)
            or config.revision != row.config_revision or config.changed_at is None
            or user.classroom_id != row.classroom_id_at_capture
            or not profiles.can_read(pref, user, config, row.subject)
            or pref.generation != row.generation or pref.record_since is None
            or profiles.naive_utc(msg.created_at) < max(
                profiles.cutoff(pref, row.subject), profiles.naive_utc(config.changed_at),
            )):
        return False
    if ai.authorize is _trial_permission:
        receipt = _trial_consent(pref, row.generation, msg.created_at)
        if (not receipt or receipt != permission
                or receipt != (row.evidence_json or {}).get("trial_consent")
                or not help_ai.school_text(msg.content, (user.full_name, user.username, user.student_no))):
            return False
    return True


def _allow_ai_attempt(factory, job, ai: help_ai.HelpGoalAI) -> str | None:
    with factory() as db:
        row = db.get(Evidence, job.evidence_id)
        now = profiles.now_utc()
        if (not _current_lease(row, job, now) or profiles.naive_utc(row.expires_at) <= now
                or profiles.naive_utc(row.created_at) <= profiles.retry_cutoff(now)):
            return None
        sources = _sources(db, row)
        if (not sources or sources[0].content != job.text
                or not _authorized(db, row, row.classroom_id_at_capture, sources[0].created_at)):
            return None
        permission = _ai_permission(db, row, sources[0], ai)
        if not permission or not _still_allowed_ai(db, job, permission, ai):
            return None
        return permission


def finish(factory, job: RuleJob, extracted: dict | None, *,
           ai: help_ai.HelpGoalAI | None = None, ai_result: help_ai.HelpGoalResult | None = None) -> str:
    with _write_session(factory) as db:
        row = db.get(Evidence, job.evidence_id)
        now = profiles.now_utc()
        if not _current_lease(row, job, now):
            return "lost"
        if profiles.naive_utc(row.created_at) <= profiles.retry_cutoff(now):
            db.delete(row)
            return "lost"
        row.lease_until = row.lease_token = None
        sources = _sources(db, row)
        if (not sources or profiles.naive_utc(row.expires_at) <= now
                or not _authorized(db, row, row.classroom_id_at_capture, sources[0].created_at)
                or sources[0].content != job.text or rules.evidenced_reply(sources[1].content) != job.reply):
            row.state = "failed"
            row.origin_ref = row.origin_assistant_message_id = row.evidence_json = None
            return "lost"
        if job.context.task_source == "verified_image" and _verified_image_task(row, sources[0]) != job.context.task_text:
            extracted = None
        if row.origin_assistant_message_id is not None and (
            not row.origin_ref or not _verified_origin(
                db, sources[0], (row.origin_assistant_message_id, row.origin_ref["option_index"]),
            )
        ):
            extracted = None
        if extracted is None:
            row.evidence_json = None
            row.state = "pending" if row.attempts < MAX_ATTEMPTS else "failed"
            row.next_attempt_at = now + timedelta(seconds=2**row.attempts, milliseconds=row.id % 1000)
            return "retry" if row.state == "pending" else "failed"
        dependent = any(seg["support_dependency"] == "after_hint" or seg["uptake"] != "unknown"
                        for seg in extracted["segments"])
        if dependent and job.prior_hint_id:
            prior, hint, _ = _previous_hint(db, row, sources[0], job.problem_key)
            if not prior or hint.id != job.prior_hint_id or prior.revision != job.prior_revision:
                row.state = "pending"
                row.evidence_json = None
                row.next_attempt_at = now
                return "retry"
            row.prior_hint_message_id = hint.id
        if ai_result and ai and ai_result.permission == _ai_permission(db, row, sources[0], ai):
            help_ai.add_goal(extracted["segments"][0], ai_result.goal)
        if row.origin_assistant_message_id is None:
            row.origin_ref = None
        row.problem_key = job.problem_key
        row.problem_identity_kind = "explicit_stem" if job.problem_key else "unconfirmed"
        row.evidence_json = extracted
        public = profiles.summarize_row(row)
        row.state = "ready" if public["actions"] or public["uptake_status"] != "unknown" else "abstained"
        row.next_attempt_at = None
        return row.state


class QuestionProfileCollector:
    def __init__(self, factory=SessionLocal, *, help_goal_ai: help_ai.HelpGoalAI | None = None):
        self.factory = factory
        self.help_goal_ai = help_goal_ai
        self._ai_task: asyncio.Task[help_ai.HelpGoalResult | None] | None = None
        self.queue = asyncio.Queue(maxsize=QUEUE_CAPACITY)
        self.snapshot = None
        self.counters = Counter()
        self.delays = deque(maxlen=256)
        self.pilot_size = 0
        self._retry_origins: OrderedDict[tuple[int, str], RetryOrigin] = OrderedDict()
        self._origin_lock = Lock()

    @contextmanager
    def isolated_chat_hook(self):
        try:
            yield
        except Exception:
            self.counters["chat_hook_failed"] += 1

    def clear_retry_origins(self, student_id=None, subject=None):
        with self._origin_lock:
            for key, receipt in list(self._retry_origins.items()):
                if (student_id is None or student_id == receipt.student_id) and (subject is None or subject == receipt.subject):
                    del self._retry_origins[key]

    def _trim_retry_origins(self, snapshot):
        with self._origin_lock:
            for key, receipt in list(self._retry_origins.items()):
                consent = snapshot[1].get(receipt.student_id) if snapshot else None
                if (receipt.expires <= monotonic() or not consent or snapshot[0].revision != receipt.config_revision
                        or receipt.subject not in snapshot[0].subjects or consent[:2] != (receipt.generation, receipt.classroom_id)
                        or receipt.started_at < consent[2][receipt.subject]):
                    del self._retry_origins[key]

    def remember_retry_origin(self, db, *, request_id, student_id, subject, classroom_id,
                              started_at, conversation_id, user_message_id, origin):
        if not self.admits(student_id, classroom_id) or not user_message_id:
            return
        with self._origin_lock:
            config = profiles.read_config(db)
            pref = profiles.current_preference(db, student_id)
            if not pref or subject not in config.subjects:
                return
            receipt = RetryOrigin(
                student_id, subject, classroom_id, pref.generation, config.revision, started_at,
                conversation_id, user_message_id, origin, monotonic() + get_settings().chat_request_replay_ttl_seconds,
            )
            if self._retry_origin_valid(db, receipt, started_at):
                key = (student_id, request_id)
                self._retry_origins[key] = receipt
                self._retry_origins.move_to_end(key)
                if len(self._retry_origins) > QUEUE_CAPACITY:
                    self._retry_origins.popitem(last=False)

    def retry_origin(self, db, *, request_id, student_id, subject, classroom_id, started_at,
                     conversation_id, user_message_id):
        with self._origin_lock:
            receipt = self._retry_origins.pop((student_id, request_id), None)
        if (receipt and receipt.expires > monotonic() and receipt.subject == subject
                and receipt.classroom_id == classroom_id and receipt.conversation_id == conversation_id
                and receipt.user_message_id == user_message_id and self._retry_origin_valid(db, receipt, started_at)):
            return receipt.origin
        return None

    @staticmethod
    def _retry_origin_valid(db, receipt, started_at):
        question = db.get(Message, receipt.user_message_id)
        conversation = db.get(Conversation, receipt.conversation_id)
        return bool(
            question and question.role == MessageRole.USER and question.conversation_id == receipt.conversation_id
            and conversation and conversation.student_id == receipt.student_id and conversation.deleted_by_student_at is None
            and _authorized(db, receipt, receipt.classroom_id, min(
                receipt.started_at, started_at, profiles.naive_utc(question.created_at),
            ))
            and _verified_origin(db, question, receipt.origin)
        )

    def refresh(self):
        with self.factory() as db:
            config = profiles.read_config(db)
            if not config.enabled:
                return None, 0
            listed = or_(User.id.in_(config.student_ids), User.classroom_id.in_(config.classroom_ids))
            current = Preference.notice_version == profiles.NOTICE_VERSION
            if not config.all_students:
                current = and_(current, listed)
            legacy = and_(Preference.notice_version == profiles.LEGACY_NOTICE_VERSION, listed)
            pairs = db.execute(select(User, Preference).join(Preference, User.id == Preference.student_id).where(
                Preference.record_enabled.is_(True), or_(current, legacy),
                User.role == UserRole.STUDENT, User.is_active.is_(True), User.graduated_at.is_(None),
            ).limit(PILOT_LIMIT + 1)).all()
            if len(pairs) > PILOT_LIMIT:
                return None, 0
            enabled = {
                user.id: (pref.generation, user.classroom_id,
                          {subject: profiles.cutoff(pref, subject) for subject in config.subjects})
                for user, pref in pairs if profiles.eligible_user(user, config) and pref.record_since
            }
            return (config, enabled, monotonic()), len(enabled)

    def admits(self, student_id, classroom_id):
        snapshot = self.snapshot
        if not snapshot or monotonic() - snapshot[2] >= SNAPSHOT_TTL:
            return False
        consent = snapshot[1].get(student_id)
        return bool(consent and consent[1] == classroom_id)

    def offer(self, *, student_id, conversation_id, user_message_id, assistant_message_id,
              subject, classroom_id, started_at, image_anchor=False, origin=None):
        snapshot = self.snapshot
        if not snapshot or monotonic() - snapshot[2] >= SNAPSHOT_TTL or not user_message_id:
            return
        config, enabled, _ = snapshot
        consent = enabled.get(student_id)
        if (not consent or consent[1] != classroom_id or subject not in config.subjects
                or started_at < max(consent[2][subject], profiles.naive_utc(config.changed_at))):
            return
        self.counters["eligible"] += 1
        try:
            self.queue.put_nowait(CompletedTurn(
                student_id, conversation_id, user_message_id, assistant_message_id, subject, classroom_id,
                started_at, profiles.now_utc(), consent[0], config.revision, image_anchor, origin,
            ))
        except asyncio.QueueFull:
            self.counters["queue_full"] += 1
        except Exception:
            self.counters["offer_failed"] += 1
        else:
            self.counters["queued"] += 1

    async def _try_ai(self, job: RuleJob, ai: help_ai.HelpGoalAI) -> help_ai.HelpGoalResult | None:
        # A client that has not finished cancelling still occupies the only slot.
        if self._ai_task is not None and not self._ai_task.done():
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + help_ai.TIMEOUT_SECONDS
        active = True

        def authorize_send() -> str | None:
            # Run at the pull boundary with no thread or event-loop handoff after the check.
            return _allow_ai_attempt(self.factory, job, ai) if active else None

        task = self._ai_task = asyncio.create_task(ai.classify(job.text, authorize_send, deadline))
        try:
            done, _ = await asyncio.wait((task,), timeout=max(0, deadline - loop.time()))
        finally:
            active = False
            if not task.done():
                task.cancel()
        if task in done and not task.cancelled() and loop.time() < deadline:
            return task.result()
        return None

    async def _process_job(self, *, school_ai: help_ai.HelpGoalAI | None = None):
        job = await asyncio.to_thread(claim, self.factory)
        if job is None:
            return None, None
        try:
            extracted = await asyncio.to_thread(rules.classify, job.text, job.reply, context=job.context)
        except Exception:
            extracted = None
        ai = self.help_goal_ai or school_ai
        ai_result = None
        if ai and extracted and help_ai.eligible_text(job.text, extracted):
            # Rejected school inputs never open a connection. The request body rechecks at send time.
            if ai is not school_ai or await asyncio.to_thread(_allow_ai_attempt, self.factory, job, ai):
                # Claim commits attempt 1, so a reclaimed lease cannot send again.
                ai_result = await self._try_ai(job, ai)
        outcome = await asyncio.to_thread(finish, self.factory, job, extracted, ai=ai, ai_result=ai_result)
        return outcome, job.source_at

    async def run(self):
        # Create the Queue per event loop, including subsequent app lifespans.
        self.queue = asyncio.Queue(maxsize=QUEUE_CAPACITY)
        refresh_at = 0.0
        purge_at = 0.0
        school_ai = help_ai.HelpGoalAI(
            profiles.now_utc(), _trial_permission, help_ai.school_completion(self.factory),
        )
        try:
            while True:
                timestamp = monotonic()
                if timestamp >= refresh_at:
                    try:
                        self.snapshot, self.pilot_size = await asyncio.to_thread(self.refresh)
                    except SQLAlchemyError:
                        self.snapshot, self.pilot_size = None, 0
                        self.counters["snapshot_failed"] += 1
                    self._trim_retry_origins(self.snapshot)
                    refresh_at = timestamp + SNAPSHOT_PERIOD
                if timestamp >= purge_at:
                    try:
                        await asyncio.to_thread(self._purge)
                    except SQLAlchemyError:
                        self.counters["purge_failed"] += 1
                    purge_at = timestamp + 60
                pointer = None
                with suppress(TimeoutError):
                    pointer = await asyncio.wait_for(self.queue.get(), timeout=0.25 if self.snapshot else 2)
                if pointer:
                    try:
                        if not await asyncio.to_thread(register, self.factory, pointer):
                            self.counters["registration_discarded"] += 1
                    except SQLAlchemyError:
                        self.counters["registration_failed"] += 1
                if self.snapshot:
                    try:
                        outcome, source_at = await self._process_job(school_ai=school_ai)
                        if outcome:
                            self.counters[outcome] += 1
                        if source_at and outcome in {"ready", "abstained"}:
                            self.delays.append((profiles.now_utc() - profiles.naive_utc(source_at)).total_seconds())
                    except SQLAlchemyError:
                        self.counters["worker_failed"] += 1
        finally:
            self.snapshot = None
            self.pilot_size = 0
            self.clear_retry_origins()

    def _purge(self):
        with self.factory() as reader:
            if not reader.scalar(select(Evidence.id).limit(1)) and not reader.scalar(select(Preference.student_id).limit(1)):
                return
        with _write_session(self.factory) as db:
            profiles.purge_expired(db, profiles.now_utc())

    def status(self):
        if self.pilot_size < profiles.MIN_PILOT_AGGREGATE:
            return None
        delays = sorted(self.delays)
        return {
            "queue_depth": self.queue.qsize(), "queue_capacity": QUEUE_CAPACITY,
            "counters": dict(self.counters),
            "completion_to_record_p95_seconds": delays[max(0, (len(delays) * 95 + 99) // 100 - 1)] if delays else None,
        }


question_profile_collector = QuestionProfileCollector()
