"""Isolated contract tests for the paid teach-back metering and dispatch seam."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from hashlib import sha256
import asyncio
import json
import os
from threading import Barrier, Lock
from uuid import uuid4

import httpx
import pytest
from redis.exceptions import TimeoutError as RedisTimeout
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models import (
    AccountBillingType, ChatRequestAttempt, Conversation, LLMModelConfig, LLMProviderAccount,
    LLMUsageEvent, QuotaBillingMode, SystemConfig, User,
)
from backend.services.chat_routing_service import CHAT_ROUTING_KEY
from backend.services.llm_quota_service import LLMQuotaService
from backend.services.llm_service import ExactChatModel, LLMCallError, LLMService
from backend.services.store_service import MemoryStore, QuotaCounterKey, RedisStore
from backend.services.teach_back_quota_service import (
    TEACH_BACK_QUOTA_EPOCH_KEY, TeachBackConflict, TeachBackQuotaService,
    TeachBackQuotaUnavailable, TeachBackReservation, TeachBackSettlement,
)
from test_llm_quota_service import _create_model, _create_student


class SQLiteJournal:
    """Temporary adapter for the future teach-back journal contract."""

    def __init__(self, engine):
        self.engine = engine
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE fixture_journal (
                    attempt_id INTEGER PRIMARY KEY,
                    binding TEXT NOT NULL,
                    snapshot TEXT NOT NULL,
                    state TEXT NOT NULL,
                    intent TEXT
                )
            """))

    def accept(self, quote):
        request_hash = sha256(quote.request_id.encode()).hexdigest()
        with self.engine.begin() as conn:
            attempt = conn.scalar(
                insert(ChatRequestAttempt).values(
                    user_id=quote.user_id, request_id_hash=request_hash,
                    fingerprint=quote.fingerprint, status="running",
                ).on_conflict_do_nothing(index_elements=["user_id", "request_id_hash"])
                .returning(ChatRequestAttempt.id)
            )
            if attempt is not None:
                conn.execute(text("""
                    INSERT INTO fixture_journal VALUES (:attempt, :binding, :snapshot, 'accepted', NULL)
                """), {"attempt": attempt, "binding": quote.binding, "snapshot": json.dumps(asdict(quote))})
                return True
            same = conn.execute(text("""
                SELECT f.binding, a.fingerprint FROM chat_request_attempts AS a
                JOIN fixture_journal AS f ON f.attempt_id = a.id
                WHERE a.user_id = :user_id AND a.request_id_hash = :request_hash
            """), {"user_id": quote.user_id, "request_hash": request_hash}).one_or_none()
            if same != (quote.binding, quote.fingerprint):
                raise TeachBackConflict("Conflicting fixture owner or payload")
            return False

    def transition(self, quote, before, after, intent=None):
        with self.engine.begin() as conn:
            return conn.execute(text("""
                UPDATE fixture_journal SET state = :after, intent = :intent
                WHERE binding = :binding AND state = :before
            """), {"binding": quote.binding, "before": before, "after": after, "intent": intent}).rowcount == 1

    def lookup(self, quote):
        with self.engine.connect() as conn:
            return conn.execute(text("""
                SELECT state, intent FROM fixture_journal WHERE binding = :binding
            """), {"binding": quote.binding}).one_or_none()

    def restore(self, binding):
        with self.engine.connect() as conn:
            snapshot = conn.scalar(
                text("SELECT snapshot FROM fixture_journal WHERE binding = :binding"), {"binding": binding},
            )
        fields = json.loads(snapshot)
        fields["model"] = ExactChatModel(**fields["model"])
        for column in ("student_school_keys", "provider_keys"):
            fields[column] = tuple(QuotaCounterKey(**entry) for entry in fields[column])
        quote = TeachBackReservation(**fields)
        assert quote.binding == binding
        return quote

    def begin_reservation(self, quote):
        return self.transition(quote, "accepted", "reserving")

    def confirm_reservation(self, quote):
        assert self.transition(quote, "reserving", "reserved")

    def begin_dispatch(self, quote):
        return self.transition(quote, "reserved", "dispatching")

    def confirm_cancellation(self, quote):
        self.transition(quote, "reserved", "cancelling")
        return self.lookup(quote) == ("cancelling", None)

    def save_settlement(self, quote, intent):
        assert self.transition(quote, "dispatching", "settling", json.dumps(asdict(intent)))

    def read_settlement(self, quote):
        row = self.lookup(quote)
        if row is not None and row.state == "settling":
            return TeachBackSettlement(**json.loads(row.intent))
        return None


@pytest.fixture
def database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'teach-back.sqlite3'}", connect_args={"timeout": 12})
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    journal = SQLiteJournal(engine)
    with session_factory() as db:
        student = _create_student(db)
        model, policy = _create_model(db, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        policy.user_daily_request_limit = 5
        policy.school_daily_request_limit = 8
        policy.provider_rolling_5h_request_limit = 3
        policy.provider_weekly_request_limit = 3
        policy.fail_closed_on_store_error = False
        model.provider_account.base_url = "https://selected.invalid"
        conversation = Conversation(student_id=student.id, subject="物理")
        db.add(conversation)
        db.commit()
        yield session_factory, journal, (student.id, conversation.id, model.id)
    engine.dispose()


@pytest.fixture
def redis_scope():
    url = os.environ.get("STUDYAGENT_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set STUDYAGENT_TEST_REDIS_URL to an isolated Redis instance")
    # Use only an explicitly supplied test Redis and isolate keys for each test.
    prefix = f"qa-teach-back-{uuid4().hex}"
    store = RedisStore(url, prefix)
    run_id = store.client.info("server")["run_id"]
    store.set(TEACH_BACK_QUOTA_EPOCH_KEY, run_id)
    try:
        yield store, run_id
    finally:
        owned = list(store.client.scan_iter(match=f"{prefix}:*"))
        if owned:
            store.client.delete(*owned)
        store.client.close()


def service_for(database, redis_scope):
    factory, journal, _ = database
    store, run_id = redis_scope
    return TeachBackQuotaService(store, journal, redis_run_id=run_id, session_factory=factory)


def prepare(service, database, request_id="fixture-id", raw="physics explanation"):
    factory, _, (owner, conversation, model_id) = database
    with factory() as db:
        return service.prepare(
            user=db.get(User, owner), conversation_id=conversation, request_id=request_id,
            fingerprint=sha256(raw.encode()).hexdigest(), model_config=db.get(LLMModelConfig, model_id),
        )


def reserve(service, quote):
    assert service.journal.accept(quote)
    assert service.reserve(quote)
    service.journal.confirm_reservation(quote)


def balances(store, quote):
    keys = quote.student_school_keys + quote.provider_keys
    return [item.used for item in store.quota_snapshot(list(keys))]


def usage_row(database, event_id):
    factory, _, _ = database
    with factory() as db:
        return db.get(LLMUsageEvent, event_id)


def usage_count(database):
    factory, _, _ = database
    with factory() as db:
        return db.scalar(select(func.count()).select_from(LLMUsageEvent))


def test_old_refund_allows_fourth_and_teach_back_stops_at_same_provider_limit(database, redis_scope):
    service = service_for(database, redis_scope)
    store, run_id = redis_scope
    factory, _, (owner, conversation, model_id) = database
    with factory() as db:
        old = LLMQuotaService(store=store)
        for i in range(3):
            hold = old.check_and_reserve(
                db=db, user=db.get(User, owner), model_config=db.get(LLMModelConfig, model_id),
                request_id=f"old-{i}", prompt_messages=[],
            )
            assert hold.allowed
            old.reconcile(
                db=db, reservation=hold, conversation_id=conversation,
                charge_quota=i < 2, total_tokens=15, source="fixture_old", estimated=False,
            )
        quote = prepare(service, database, "new-old-proof")
        assert balances(store, quote) == [2, 2, 2, 2]
        fourth = old.check_and_reserve(
            db=db, user=db.get(User, owner), model_config=db.get(LLMModelConfig, model_id),
            request_id="old-3", prompt_messages=[],
        )
        assert fourth.allowed
        old.release(fourth)
    # A separate namespace gives the fixed path the same starting allowance.
    fresh = RedisStore(os.environ["STUDYAGENT_TEST_REDIS_URL"], f"{store.prefix}:split")
    fresh.set(TEACH_BACK_QUOTA_EPOCH_KEY, run_id)
    try:
        service = service_for(database, (fresh, run_id))
        for i in range(3):
            quote = prepare(service, database, f"split-{i}")
            reserve(service, quote)
            assert service.claim_dispatch(quote)
            intent = TeachBackSettlement(i < 2, prompt_tokens=8, completion_tokens=7, total_tokens=15)
            service.journal.save_settlement(quote, intent)
            event_id = service.settle(quote, intent)
            assert service.settle(quote, intent) == event_id
            assert usage_row(database, event_id).request_count == int(i < 2)
            assert usage_row(database, event_id).total_tokens == 15
        last = prepare(service, database, "split-3")
        assert service.journal.accept(last)
        assert not service.reserve(last)
        assert balances(fresh, last) == [2, 2, 3, 3]
        assert usage_count(database) == 6
    finally:
        fresh.client.close()


def test_reserve_reply_lost_recovers_existing_hold_and_cancellation_releases_once(database, redis_scope, monkeypatch):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    assert service.journal.accept(quote)
    redis_script = service._transition

    def lose_reply(*args, **kwargs):
        assert redis_script(*args, **kwargs) == "ok"
        raise RedisTimeout("synthetic lease response lost")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_transition", lose_reply)
        with pytest.raises(TeachBackQuotaUnavailable):
            service.reserve(quote)
    with pytest.raises(TeachBackConflict):
        service.reserve(quote)
    service.confirm_reserved(quote)
    service.journal.confirm_reservation(quote)
    assert balances(service.store, quote) == [1, 1, 1, 1]
    with monkeypatch.context() as patch:
        patch.setattr(service, "_transition", lose_reply)
        with pytest.raises(TeachBackQuotaUnavailable):
            service.release_before_dispatch(quote)
    service.release_before_dispatch(quote)
    with pytest.raises(TeachBackConflict):
        service.claim_dispatch(quote)
    assert balances(service.store, quote) == [0, 0, 0, 0]
    assert usage_count(database) == 0


@pytest.mark.parametrize("lost", ["epoch", "receipt", "counter"])
def test_missing_state_blocks_dispatch_without_recreating_it(database, redis_scope, lost):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    reserve(service, quote)
    lost_key = {
        "epoch": TEACH_BACK_QUOTA_EPOCH_KEY,
        "receipt": quote.key,
        "counter": quote.provider_keys[0].key,
    }[lost]
    service.store.delete(lost_key)
    with pytest.raises(TeachBackQuotaUnavailable):
        service.claim_dispatch(quote)
    with pytest.raises(TeachBackConflict):
        service.claim_dispatch(quote)
    assert service.store.get(lost_key) is None
    assert usage_count(database) == 0
    if lost == "counter":
        new = prepare(service, database, "new-after-live-counter-loss")
        assert service.journal.accept(new)
        with pytest.raises(TeachBackQuotaUnavailable):
            service.reserve(new)
        assert service.store.get(lost_key) is None


def test_wrong_run_id_and_memory_fallback_fail_closed(database, redis_scope):
    store, _ = redis_scope
    with pytest.raises(TeachBackQuotaUnavailable):
        service_for(database, (MemoryStore(), "a" * 40))
    other_run = "a" * 40
    service = service_for(database, (store, other_run))
    quote = prepare(service, database)
    store.set(TEACH_BACK_QUOTA_EPOCH_KEY, other_run)
    assert service.journal.accept(quote)
    with pytest.raises(TeachBackQuotaUnavailable):
        service.reserve(quote)
    assert balances(store, quote) == [0, 0, 0, 0]


@pytest.mark.parametrize("fault", ["redis_reply_lost", "sql_before_commit", "sql_commit_reply_lost"])
def test_same_intent_recovers_after_settlement_error(database, redis_scope, monkeypatch, fault):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    reserve(service, quote)
    assert service.claim_dispatch(quote)
    intent = TeachBackSettlement(False, total_tokens=15)
    service.journal.save_settlement(quote, intent)

    def lose_redis_reply(*args, **kwargs):
        assert original_redis(*args, **kwargs) == "ok"
        raise RedisTimeout("synthetic settlement reply lost")

    def failing_db():
        db = original_factory()
        commit = db.commit

        def fail_commit():
            if fault == "sql_commit_reply_lost":
                commit()
            raise TimeoutError("synthetic SQL commit failure")

        db.commit = fail_commit
        return db

    original_redis, original_factory = service._transition, service.session_factory
    with monkeypatch.context() as patch:
        if fault == "redis_reply_lost":
            patch.setattr(service, "_transition", lose_redis_reply)
        else:
            patch.setattr(service, "session_factory", failing_db)
        with pytest.raises(TeachBackQuotaUnavailable if fault == "redis_reply_lost" else TimeoutError):
            service.settle(quote, intent)
    assert usage_count(database) == int(fault == "sql_commit_reply_lost")
    recovered = service_for(database, redis_scope)
    persisted_quote = recovered.journal.restore(quote.binding)
    assert recovered.settle(persisted_quote, intent) == recovered.settle(persisted_quote, intent)
    assert usage_count(database) == 1
    assert balances(service.store, quote) == [0, 0, 1, 1]


def test_settlement_checks_intent_scope_and_ledger_without_swallowing_other_integrity_errors(database, redis_scope):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    reserve(service, quote)
    assert service.claim_dispatch(quote)
    intent = TeachBackSettlement(True, total_tokens=15)
    service.journal.save_settlement(quote, intent)
    with pytest.raises(TeachBackConflict):
        service.settle(quote, replace(intent, total_tokens=16))
    with pytest.raises(TeachBackConflict):
        service.settle(replace(quote, fingerprint="f" * 64), intent)
    with pytest.raises(TeachBackConflict):
        service.settle(replace(quote, user_id=quote.user_id + 1), intent)
    factory, journal, _ = database
    with journal.engine.begin() as conn:
        conn.execute(text("""
            CREATE TRIGGER fixture_abort_ledger BEFORE INSERT ON llm_usage_events
            BEGIN SELECT RAISE(ABORT, 'fixture unrelated ledger integrity error'); END
        """))
    with pytest.raises(IntegrityError, match="fixture unrelated ledger integrity error"):
        service.settle(quote, intent)
    with journal.engine.begin() as conn:
        conn.execute(text("DROP TRIGGER fixture_abort_ledger"))
    event_id = service.settle(quote, intent)
    with factory.begin() as db:
        db.get(LLMUsageEvent, event_id).total_tokens += 1
    with pytest.raises(TeachBackConflict):
        service.settle(quote, intent)
    assert balances(service.store, quote) == [1, 1, 1, 1]


def test_lost_redis_before_sql_settlement_is_unknown_but_committed_ledger_can_be_read(database, redis_scope):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    reserve(service, quote)
    assert service.claim_dispatch(quote)
    intent = TeachBackSettlement(True, total_tokens=15)
    service.journal.save_settlement(quote, intent)
    event_id = service.settle(quote, intent)
    pending = prepare(service, database, "pending")
    reserve(service, pending)
    assert service.claim_dispatch(pending)
    service.journal.save_settlement(pending, intent)
    service.store.delete(pending.key)
    service.store.delete(TEACH_BACK_QUOTA_EPOCH_KEY)
    with pytest.raises(TeachBackQuotaUnavailable):
        service.settle(pending, intent)
    assert service.settle(quote, intent) == event_id
    assert not service.journal.accept(quote)
    assert usage_count(database) == 1


def model_service(database, respond):
    llm = LLMService()
    llm._session_factory = database[0]
    llm._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True)
    return llm


@pytest.mark.parametrize(
    "outcome", ["successful", "429", "timeout", "disconnect", "redirect", "changed_model", "changed_endpoint"],
)
def test_exact_provider_sends_at_most_once_and_retains_dispatched_quota(database, redis_scope, outcome):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    reserve(service, quote)
    seen = []

    def respond(request):
        seen.append((request.url.host, json.loads(request.content)["model"]))
        if outcome == "429":
            return httpx.Response(429, json={"base_resp": {"status_code": 1002}})
        if outcome == "timeout":
            raise httpx.ReadTimeout("fake timeout", request=request)
        if outcome == "disconnect":
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        if outcome == "redirect":
            return httpx.Response(307, headers={"Location": "https://wrong-account.invalid/v1/chat/completions"})
        return httpx.Response(200, text=(
            'data: {"choices":[{"delta":{"content":"synthetic"},"finish_reason":"stop"}]}\n\n'
            'data: {"usage":{"prompt_tokens":8,"completion_tokens":7,"total_tokens":15}}\n\n'
            'data: [DONE]\n\n'
        ))

    if outcome in {"changed_model", "changed_endpoint"}:
        with database[0].begin() as db:
            selected = db.get(LLMModelConfig, quote.model.config_id)
            if outcome == "changed_model":
                selected.provider_model = "unexpected-model"
            else:
                selected.provider_account.base_url = "https://unexpected-endpoint.invalid"

    async def run():
        llm = model_service(database, respond)

        async def send():
            return [event async for event in service.stream_events(quote, llm=llm, messages=[])]

        try:
            if outcome == "successful":
                events = await send()
                assert [event.type for event in events] == ["chunk", "usage"]
                assert all(event.model_key == quote.model.model_key and not event.used_fallback for event in events)
                assert events[-1].usage.total_tokens == 15
            else:
                expected = {"timeout": httpx.ReadTimeout, "redirect": httpx.HTTPStatusError}.get(outcome, LLMCallError)
                with pytest.raises(expected) as failure:
                    await send()
                if outcome == "429":
                    assert failure.value.code == "upstream_busy"
                if outcome == "disconnect":
                    assert not failure.value.rejected_before_output
            if outcome not in {"changed_model", "changed_endpoint"}:
                with pytest.raises(TeachBackConflict):
                    await send()
        finally:
            await llm.aclose()

    asyncio.run(run())
    if outcome in {"changed_model", "changed_endpoint"}:
        assert not seen
        service.release_before_dispatch(quote)
        assert balances(service.store, quote) == [0, 0, 0, 0]
    else:
        assert seen == [("selected.invalid", quote.model.provider_model)]
        with pytest.raises(TeachBackConflict):
            service.release_before_dispatch(quote)
        if outcome in ("successful", "429"):
            intent = TeachBackSettlement(outcome == "successful", total_tokens=15 if outcome == "successful" else 0)
            service.journal.save_settlement(quote, intent)
            assert service.settle(quote, intent)
            student_count = int(outcome == "successful")
            assert balances(service.store, quote) == [student_count, student_count, 1, 1]
        else:
            with pytest.raises(TeachBackConflict):
                service.settle(quote, TeachBackSettlement(False))
            assert balances(service.store, quote) == [1, 1, 1, 1]


def test_strict_chat_can_switch_accounts_but_teach_back_never_does(database, redis_scope):
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    with database[0].begin() as db:
        spare = LLMProviderAccount(
            provider_name=quote.model.provider_name, display_name="Spare fixture",
            base_url="https://spare.invalid", api_key="fixture-only",
            account_billing_type=AccountBillingType.TOKEN_PLAN,
        )
        db.add(spare)
        db.flush()
        db.add(LLMModelConfig(
            model_key="exact-model-spare", display_name="Spare fixture",
            provider_account_id=spare.id, provider_model=quote.model.provider_model,
        ))
        db.add(SystemConfig(key=CHAT_ROUTING_KEY, value='{"answer_fallback_keys":["exact-model-spare"]}'))
    calls = []

    def reject(request):
        calls.append(request.url.host)
        return httpx.Response(429, json={"base_resp": {"status_code": 1002}})

    async def run():
        llm = model_service(database, reject)
        try:
            with pytest.raises(LLMCallError):
                await anext(llm.stream_events([], "", model_key=quote.model.model_key, strict_model=True))
            assert calls == ["selected.invalid", "spare.invalid"]
            calls.clear()
            reserve(service, quote)
            with pytest.raises(LLMCallError):
                await anext(service.stream_events(quote, llm=llm, messages=[]))
            assert calls == ["selected.invalid"]
        finally:
            await llm.aclose()

    asyncio.run(run())
    assert balances(service.store, quote) == [1, 1, 1, 1]


def test_eight_concurrent_attempts_and_eight_settlers_share_one_post_and_ledger(database, redis_scope, monkeypatch):
    participants = 8
    factory, journal, _ = database
    store, run_id = redis_scope
    service = service_for(database, redis_scope)
    quote = prepare(service, database)
    accept_gate = Barrier(participants, timeout=12)
    settle_gate = Barrier(participants, timeout=12)
    seen = []
    lock = Lock()

    def respond(request):
        with lock:
            seen.append(request.url.host)
        return httpx.Response(200, text=(
            'data: {"choices":[{"delta":{"content":"synthetic"},"finish_reason":"stop"}]}\n\n'
            'data: [DONE]\n\n'
        ))

    def submit(_):
        # Same Redis server/prefix through separate clients plus independent SQL sessions.
        instance = RedisStore(os.environ["STUDYAGENT_TEST_REDIS_URL"], store.prefix)
        worker = TeachBackQuotaService(instance, journal, redis_run_id=run_id, session_factory=factory)
        try:
            accept_gate.wait()
            if not journal.accept(quote):
                return "read-only"
            assert worker.reserve(quote)
            journal.confirm_reservation(quote)

            async def send():
                llm = model_service(database, respond)
                try:
                    return [event async for event in worker.stream_events(quote, llm=llm, messages=[])]
                finally:
                    await llm.aclose()

            assert asyncio.run(send())[0].content == "synthetic"
            return "dispatched"
        finally:
            instance.client.close()

    with ThreadPoolExecutor(max_workers=participants) as pool:
        outcomes = list(pool.map(submit, range(participants)))
    assert outcomes.count("dispatched") == 1
    assert seen == ["selected.invalid"]
    with pytest.raises(TeachBackConflict):
        journal.accept(replace(quote, fingerprint="f" * 64))
    intent = TeachBackSettlement(True, total_tokens=15)
    journal.save_settlement(quote, intent)
    original = service._transition

    def synchronize_after_ledger_lookup(*args, **kwargs):
        settle_gate.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_transition", synchronize_after_ledger_lookup)
    duplicate_inserts = []

    def capture_conflict(context):
        if str(context.original_exception) == "UNIQUE constraint failed: llm_usage_events.reservation_key":
            with lock:
                duplicate_inserts.append(context.original_exception)

    event.listen(journal.engine, "handle_error", capture_conflict)
    try:
        with ThreadPoolExecutor(max_workers=participants) as pool:
            event_ids = list(pool.map(lambda _: service.settle(quote, intent), range(participants)))
    finally:
        event.remove(journal.engine, "handle_error", capture_conflict)
    assert len(duplicate_inserts) == participants - 1
    assert len(set(event_ids)) == 1
    assert usage_count(database) == 1
    assert balances(store, quote) == [1, 1, 1, 1]
    assert seen == ["selected.invalid"]
