"""Opt-in metering for a single teach-back attempt."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass
from functools import partial
from hashlib import sha256
import json
import re
import sqlite3
from typing import Protocol
from urllib.parse import urlsplit

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.models.llm_model import LLMModelConfig, QuotaBillingMode
from backend.models.llm_account import AccountBillingType
from backend.models.llm_usage import LLMUsageEvent
from backend.models.user import User, UserRole
from backend.services.llm_quota_service import (
    LLMQuotaService, QuotaSettlementError, valid_provider_request_limits, valid_request_limit,
)
from backend.services.llm_service import ExactChatModel, LLMService, LLMStreamEvent, closing_llm_stream
from backend.services.metrics_service import llm_usage_recorded_total
from backend.services.store_service import QuotaCounterKey, RedisStore


# The marker is provisioned only after recovery has established quota continuity.
TEACH_BACK_QUOTA_EPOCH_KEY = "quota:teach-back:verified-redis-run"
_SOURCE = "teach_back"


def supports_teach_back_policy(model: LLMModelConfig) -> bool:
    policy = model.quota_policy
    if policy is None:
        return False
    provider_limit = policy.provider_rolling_5h_request_limit or policy.provider_weekly_request_limit
    if policy.billing_mode == QuotaBillingMode.REQUEST_COUNT:
        school_limit = policy.school_daily_request_limit
        return (
            valid_request_limit(policy.user_daily_request_limit)
            and (school_limit is None or valid_request_limit(school_limit))
            and valid_provider_request_limits(policy)
        )
    if policy.billing_mode == QuotaBillingMode.TOKEN_USAGE:
        return bool(provider_limit and policy.user_daily_token_limit and policy.max_completion_tokens)
    account = model.provider_account
    try:
        url = urlsplit(account.base_url)
    except ValueError:
        return False
    return (
        account.account_billing_type == AccountBillingType.LOCAL
        and url.scheme in {"http", "https"} and url.hostname in {"127.0.0.1", "::1", "localhost"}
        and "@" not in url.netloc and not provider_limit
    )


class TeachBackConflict(ValueError):
    """The operation cannot be applied to this durable attempt or receipt."""


class TeachBackQuotaUnavailable(QuotaSettlementError):
    """The store cannot confirm a required quota operation."""


@dataclass(frozen=True)
class TeachBackReservation:
    user_id: int
    conversation_id: int
    request_id: str
    fingerprint: str
    model: ExactChatModel
    redis_run_id: str
    redis_prefix: str
    student_school_keys: tuple[QuotaCounterKey, ...]
    provider_keys: tuple[QuotaCounterKey, ...]
    ttl_seconds: int
    policy_json: str

    @property
    def key(self) -> str:
        # Keep the new receipt separate from ordinary chat and classifier receipts.
        return f"quota:reservation:teach_back:{self.user_id}:{sha256(self.request_id.encode()).hexdigest()}"

    @property
    def binding(self) -> str:
        return _digest(asdict(self))

    @property
    def billing_mode(self) -> QuotaBillingMode:
        return QuotaBillingMode(json.loads(self.policy_json)["billing_mode"])

    @property
    def reserved_amount(self) -> int:
        return json.loads(self.policy_json).get("teach_back_reserved_tokens", 1)

    @classmethod
    def restore(cls, stored: dict) -> TeachBackReservation:
        fields = dict(stored)
        fields["model"] = ExactChatModel(**fields["model"])
        for field in ("student_school_keys", "provider_keys"):
            fields[field] = tuple(QuotaCounterKey(**item) for item in fields[field])
        return cls(**fields)


@dataclass(frozen=True)
class TeachBackSettlement:
    charge_quota: bool
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    reasoning_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0
    estimated: bool = False
    confirmed_rejection: bool = False

    def __post_init__(self) -> None:
        for field, value in asdict(self).items():
            if field in {"charge_quota", "estimated", "confirmed_rejection"}:
                valid = type(value) is bool
            else:
                valid = type(value) is int and value >= 0
            if not valid:
                raise ValueError("Invalid teach-back settlement")
        if self.confirmed_rejection and any(value for name, value in asdict(self).items() if name != "confirmed_rejection"):
            raise ValueError("A confirmed rejection cannot carry use or a student charge")


class TeachBackJournal(Protocol):
    """Caller owns the durable journal, including access checks and CAS commits."""

    def begin_reservation(self, reservation: TeachBackReservation) -> bool:
        """CAS the exact committed attempt from accepted to reserving, once."""
        ...

    def begin_dispatch(self, reservation: TeachBackReservation) -> bool:
        """CAS reserved to possibly dispatched, once and before provider I/O."""
        ...

    def confirm_cancellation(self, reservation: TeachBackReservation) -> bool:
        """Confirm durable pre-dispatch cancellation of this exact reservation."""
        ...

    def read_settlement(self, reservation: TeachBackReservation) -> TeachBackSettlement | None:
        """Return the immutable intent committed after a known dispatch outcome."""
        ...


def _digest(fields: dict) -> str:
    return sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class TeachBackQuotaService:
    """Metered pilot service with verified Redis continuity and a durable journal."""

    # A single receipt splits the existing counters without a partial two-key reservation.
    # A witness has the same TTL as its quota key and detects a missing live shared counter.
    _TRANSITION = """
    local run = ARGV[1]
    if redis.call('GET', KEYS[1]) ~= run
        or string.match(redis.call('INFO', 'server'), 'run_id:([a-f0-9]+)') ~= run
        or string.match(redis.call('INFO', 'stats'), 'evicted_keys:(%d+)') ~= '0' then
      return 'unknown'
    end

    if ARGV[2] == 'verify' then return 'ok' end

    local action, binding = ARGV[2], ARGV[3]
    local intent, charge = ARGV[4], tonumber(ARGV[5])
    local ttl, student_count, reserved = tonumber(ARGV[6]), tonumber(ARGV[7]), tonumber(ARGV[8])
    local counter_count = (#KEYS - 2) / 2
    local receipt_key = KEYS[2]
    local raw = redis.call('GET', receipt_key)
    local receipt
    if raw then
      receipt = cjson.decode(raw)
      if receipt.binding ~= binding then return 'conflict' end
    end

    if action == 'reserve' then
      if receipt then return 'conflict' end
    else
      if not receipt then return 'unknown' end
      if action == 'release' and receipt.state == 'released' then return 'ok' end
      if action == 'settle' and receipt.state == 'settled' then
        if receipt.intent ~= intent then return 'conflict' end
      elseif action == 'settle' then
        if receipt.state ~= 'dispatched' then return 'conflict' end
      elseif receipt.state ~= 'held' then
        return 'conflict'
      end
    end

    for i = 1, counter_count do
      local amount = i <= student_count and reserved or 1
      local counter = KEYS[2 + i]
      local witness = KEYS[2 + counter_count + i]
      local raw_count = redis.call('GET', counter)
      local current = tonumber(raw_count or '0')
      if raw_count and raw_count ~= '0' and not string.match(raw_count, '^[1-9]%d*$') then
        return 'unknown'
      end
      if not current or current >= 9007199254740991 then return 'unknown' end
      if action == 'reserve' then
        if not raw_count and redis.call('EXISTS', witness) == 1 then return 'unknown' end
        if current + amount >= 9007199254740991 then return 'unknown' end
        if current + amount > tonumber(ARGV[8 + i]) then return 'exhausted' end
      else
        local minimum = amount
        if receipt.state == 'settled' and i <= student_count then minimum = charge end
        if not raw_count or current < minimum then return 'unknown' end
        if action == 'settle' and receipt.state ~= 'settled' and i <= student_count
            and current - reserved + charge >= 9007199254740991 then return 'unknown' end
      end
    end

    if action == 'reserve' then
      for i = 1, counter_count do
        local counter = KEYS[2 + i]
        redis.call('INCRBY', counter, i <= student_count and reserved or 1)
        redis.call('EXPIRE', counter, ttl)
        redis.call('SET', KEYS[2 + counter_count + i], '1', 'EX', ttl)
      end
      redis.call('SET', receipt_key, cjson.encode({binding=binding, state='held'}), 'EX', ttl)
    elseif action == 'dispatch' then
      receipt.state = 'dispatched'
      redis.call('SET', receipt_key, cjson.encode(receipt), 'KEEPTTL')
    elseif action == 'release' then
      for i = 1, counter_count do redis.call('DECRBY', KEYS[2 + i], i <= student_count and reserved or 1) end
      receipt.state = 'released'
      redis.call('SET', receipt_key, cjson.encode(receipt), 'KEEPTTL')
    elseif action == 'settle' and receipt.state ~= 'settled' then
      if charge ~= reserved then
        for i = 1, student_count do redis.call('INCRBY', KEYS[2 + i], charge - reserved) end
      end
      receipt.state = 'settled'
      receipt.intent = intent
      redis.call('SET', receipt_key, cjson.encode(receipt), 'KEEPTTL')
    end
    return 'ok'
    """

    def __init__(
        self, store: RedisStore, journal: TeachBackJournal, *,
        redis_run_id: str, session_factory: Callable[[], Session],
    ) -> None:
        if not isinstance(store, RedisStore) or not re.fullmatch(r"[a-f0-9]{40}", redis_run_id):
            raise TeachBackQuotaUnavailable("Verified shared Redis is required")
        self.store = store
        self.journal = journal
        self.redis_run_id = redis_run_id
        self.session_factory = session_factory
        self._transition = store.client.register_script(self._TRANSITION)

    def prepare(
        self, *, user: User, conversation_id: int, request_id: str, fingerprint: str,
        model_config: LLMModelConfig, prompt_messages: list[dict[str, str]] | None = None,
    ) -> TeachBackReservation:
        if (
            user.role != UserRole.STUDENT or not user.id or conversation_id < 1
            or not request_id or len(request_id) > 64 or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
        ):
            raise TeachBackConflict("Invalid teach-back attempt identity")
        policy = model_config.quota_policy
        if policy is None or not supports_teach_back_policy(model_config):
            raise TeachBackConflict("Model lacks a supported teach-back policy")
        quota = LLMQuotaService(store=self.store)
        policy_snapshot = quota._policy_snapshot(policy)
        provider_keys = tuple(quota._provider_request_keys(model_config, policy))
        student_keys = ()
        if policy.billing_mode != QuotaBillingMode.FREE_LOCAL:
            if policy.billing_mode == QuotaBillingMode.TOKEN_USAGE and not prompt_messages:
                raise TeachBackConflict("Token policy requires the exact prompt for a reservation")
            keys, amount, _ = quota._reservation_keys_and_amount(user, model_config, policy, prompt_messages or [])
            student_keys = tuple(key for key in keys if key not in provider_keys)
            if policy.billing_mode == QuotaBillingMode.TOKEN_USAGE:
                policy_snapshot["teach_back_reserved_tokens"] = amount
        return TeachBackReservation(
            user_id=user.id, conversation_id=conversation_id, request_id=request_id, fingerprint=fingerprint,
            model=ExactChatModel.from_config(model_config), redis_run_id=self.redis_run_id,
            redis_prefix=self.store.prefix, student_school_keys=student_keys,
            provider_keys=provider_keys, ttl_seconds=7 * 24 * 3600, policy_json=json.dumps(policy_snapshot, sort_keys=True),
        )

    def verify_continuity(self) -> None:
        try:
            result = self._transition(
                keys=[self.store._key(TEACH_BACK_QUOTA_EPOCH_KEY)], args=[self.redis_run_id, "verify"],
            )
        except RedisError as exc:
            raise TeachBackQuotaUnavailable("Teach-back quota continuity could not be checked") from exc
        if result != "ok":
            raise TeachBackQuotaUnavailable("Teach-back quota continuity could not be confirmed")

    def reserve(self, reservation: TeachBackReservation) -> bool:
        self._verify_scope(reservation)
        if not self.journal.begin_reservation(reservation):
            raise TeachBackConflict("Reservation has no new durable claim")
        return self._apply(reservation, "reserve") != "exhausted"

    def confirm_reserved(self, reservation: TeachBackReservation) -> None:
        """Recover a lost reserve reply by checking the exact existing receipt."""
        self._apply(reservation, "inspect")

    def claim_dispatch(self, reservation: TeachBackReservation) -> bool:
        self._verify_scope(reservation)
        if not self.journal.begin_dispatch(reservation):
            raise TeachBackConflict("Dispatch has no new durable claim")
        self._apply(reservation, "dispatch")
        return True

    async def stream_events(
        self, reservation: TeachBackReservation, *, llm: LLMService, messages: list[dict[str, str]],
        deep_reasoning: bool = False, max_completion_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamEvent]:
        async with closing_llm_stream(llm.stream_exact_chat_events(
            messages, model=reservation.model, claim_dispatch=partial(self.claim_dispatch, reservation),
            deep_reasoning=deep_reasoning, max_completion_tokens=max_completion_tokens,
        )) as stream:
            async for event in stream:
                yield event

    def release_before_dispatch(self, reservation: TeachBackReservation) -> None:
        self._verify_scope(reservation)
        if not self.journal.confirm_cancellation(reservation):
            raise TeachBackConflict("Cancellation before dispatch was not confirmed")
        self._apply(reservation, "release")

    def _verify_scope(self, reservation: TeachBackReservation) -> None:
        if (reservation.redis_run_id, reservation.redis_prefix) != (self.redis_run_id, self.store.prefix):
            raise TeachBackQuotaUnavailable("Teach-back quota scope changed")

    def _apply(
        self, reservation: TeachBackReservation, action: str, *, intent: str = "", charge: int = 0,
    ) -> str:
        self._verify_scope(reservation)
        counters = reservation.student_school_keys + reservation.provider_keys
        key = self.store._key
        try:
            result = self._transition(
                keys=[key(TEACH_BACK_QUOTA_EPOCH_KEY), key(reservation.key),
                      *(key(item.key) for item in counters),
                      *(key(f"quota:teach-back:seen:{item.key}") for item in counters)],
                args=[reservation.redis_run_id, action, reservation.binding, intent, charge,
                      reservation.ttl_seconds, len(reservation.student_school_keys), reservation.reserved_amount,
                      *(item.limit for item in counters)],
            )
        except RedisError as exc:
            raise TeachBackQuotaUnavailable("Teach-back quota result unknown") from exc
        if result == "conflict":
            raise TeachBackConflict("Teach-back receipt conflicts with the operation")
        if result not in ("ok", "exhausted"):
            raise TeachBackQuotaUnavailable("Teach-back quota state could not be confirmed")
        return result

    def settle(self, reservation: TeachBackReservation, intent: TeachBackSettlement) -> int | None:
        """Return the ID of the matching SQL usage event, including after a lost reply."""
        if self.journal.read_settlement(reservation) != intent:
            raise TeachBackConflict("Settlement does not match the durable intent")
        settlement_digest = _digest(asdict(intent))
        policy = json.loads(reservation.policy_json)
        policy.update(teach_back_binding=reservation.binding, teach_back_intent=settlement_digest)
        billing = reservation.billing_mode
        request_count = int(intent.charge_quota and billing == QuotaBillingMode.REQUEST_COUNT)
        charge = request_count
        if intent.charge_quota and billing == QuotaBillingMode.TOKEN_USAGE:
            charge = intent.total_tokens or intent.prompt_tokens + intent.completion_tokens or reservation.reserved_amount
        fields = asdict(intent)
        del fields["charge_quota"]
        del fields["confirmed_rejection"]
        fields.update(
            user_id=reservation.user_id, conversation_id=reservation.conversation_id,
            request_id=reservation.request_id, model_config_id=reservation.model.config_id,
            provider_account_id=reservation.model.account_id, model_key=reservation.model.model_key,
            provider_name=reservation.model.provider_name, provider_model=reservation.model.provider_model,
            actual_model_key=reservation.model.model_key, actual_provider_model=reservation.model.provider_model,
            billing_mode=billing.value, request_count=request_count,
            source=_SOURCE, policy_snapshot_json=policy, reservation_key=reservation.key, message_id=None,
        )
        query = select(LLMUsageEvent).where(LLMUsageEvent.reservation_key == reservation.key)
        with self.session_factory() as db:
            prior = db.scalar(query)
            if prior is not None:
                if intent.confirmed_rejection:
                    raise TeachBackConflict("The rejected attempt already has a usage event")
                return self._matching_event_id(prior, fields)
            self._apply(reservation, "settle", intent=settlement_digest, charge=charge)
            if intent.confirmed_rejection:
                return None
            event = LLMUsageEvent(**fields)
            db.add(event)
            try:
                db.flush()
                event_id = event.id
                db.commit()
            except IntegrityError as exc:
                db.rollback()
                if not (
                    isinstance(exc.orig, sqlite3.IntegrityError)
                    and exc.orig.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE
                    and str(exc.orig) == "UNIQUE constraint failed: llm_usage_events.reservation_key"
                ):
                    raise
                prior = db.scalar(query)
                if prior is None:
                    raise
                return self._matching_event_id(prior, fields)
        llm_usage_recorded_total.labels(
            model_key=reservation.model.model_key, billing_mode=billing.value, source=_SOURCE,
        ).inc()
        return event_id

    @staticmethod
    def _matching_event_id(event: LLMUsageEvent, fields: dict) -> int:
        if any(getattr(event, key) != value for key, value in fields.items()):
            raise TeachBackConflict("Existing usage event conflicts with the durable intent")
        return event.id
