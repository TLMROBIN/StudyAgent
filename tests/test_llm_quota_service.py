import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import agent_config, audit_log, conversation, knowledge, user  # noqa: F401
from backend.models.llm_account import AccountBillingType, LLMProviderAccount
from backend.models.llm_model import LLMModelConfig, LLMQuotaPolicy, QuotaBillingMode
from backend.models.llm_usage import LLMUsageEvent
from backend.models.user import User, UserRole
from backend.services.llm_quota_service import LLMQuotaService, QuotaDenied, QuotaSettlementError
from backend.services.store_service import MemoryStore, QuotaCounterKey, RedisStore


def _build_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    return TestingSessionLocal


def _create_student(session: Session) -> User:
    student = User(
        username="student1",
        student_no="20260001",
        full_name="学生",
        role=UserRole.STUDENT,
        password_hash="fake-hash",
        must_change_password=False,
        is_active=True,
    )
    session.add(student)
    session.commit()
    session.refresh(student)
    return student


def _create_model(session: Session, *, billing_mode: QuotaBillingMode) -> tuple[LLMModelConfig, LLMQuotaPolicy]:
    account = LLMProviderAccount(
        provider_name="minimax" if billing_mode == QuotaBillingMode.REQUEST_COUNT else "deepseek",
        display_name="Provider",
        base_url="https://api.example.test/v1",
        api_key="secret",
        account_billing_type=(
            AccountBillingType.TOKEN_PLAN
            if billing_mode == QuotaBillingMode.REQUEST_COUNT
            else AccountBillingType.PAY_AS_YOU_GO
        ),
    )
    session.add(account)
    session.flush()
    model = LLMModelConfig(
        model_key="minimax-m27" if billing_mode == QuotaBillingMode.REQUEST_COUNT else "deepseek-chat",
        display_name="Model",
        description="",
        provider_account_id=account.id,
        provider_model="upstream-model",
        is_primary=True,
    )
    session.add(model)
    session.flush()
    policy = LLMQuotaPolicy(
        model_config_id=model.id,
        billing_mode=billing_mode,
        user_daily_request_limit=2 if billing_mode == QuotaBillingMode.REQUEST_COUNT else None,
        provider_rolling_5h_request_limit=3 if billing_mode == QuotaBillingMode.REQUEST_COUNT else None,
        user_daily_token_limit=100 if billing_mode == QuotaBillingMode.TOKEN_USAGE else None,
        max_completion_tokens=50 if billing_mode == QuotaBillingMode.TOKEN_USAGE else None,
    )
    session.add(policy)
    session.commit()
    session.refresh(model)
    session.refresh(policy)
    return model, policy


def test_memory_store_reserves_rejects_releases_and_reconciles_quota():
    store = MemoryStore()
    key = QuotaCounterKey(key="quota:req:user:1:model:minimax-m27:day:2026-05-23", limit=2)

    first = store.reserve_quota([key], "reservation-1", amount=1, ttl_seconds=3600)
    second = store.reserve_quota([key], "reservation-2", amount=1, ttl_seconds=3600)
    rejected = store.reserve_quota([key], "reservation-3", amount=1, ttl_seconds=3600)

    assert first.allowed is True
    assert second.allowed is True
    assert rejected.allowed is False
    assert rejected.exceeded_key == key.key

    store.release_quota("reservation-2")
    after_release = store.reserve_quota([key], "reservation-4", amount=1, ttl_seconds=3600)
    assert after_release.allowed is True

    token_key = QuotaCounterKey(key="quota:tok:user:1:model:deepseek-chat:day:2026-05-23", limit=100)
    reserved = store.reserve_quota([token_key], "reservation-token", amount=80, ttl_seconds=3600)
    assert reserved.allowed is True
    reconciled = store.reconcile_quota("reservation-token", actual_amount=30)
    assert reconciled.allowed is True
    snapshot = store.quota_snapshot([token_key])[0]
    assert snapshot.used == 30
    assert snapshot.remaining == 70


def test_llm_quota_service_reserves_request_count_and_rejects_when_exhausted():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        service = LLMQuotaService(store=MemoryStore())

        first = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="request-1",
            prompt_messages=[{"role": "user", "content": "函数怎么分析"}],
        )
        second = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="request-2",
            prompt_messages=[{"role": "user", "content": "函数怎么分析"}],
        )
        denied = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="request-3",
            prompt_messages=[{"role": "user", "content": "函数怎么分析"}],
        )

        assert first.allowed is True
        assert second.allowed is True
        assert isinstance(denied, QuotaDenied)
        assert denied.reason == "user_daily_limit"
        assert "你今天使用该模型的次数已用完" in denied.message
        assert "上游" not in denied.message
    finally:
        session.close()


def test_llm_quota_service_reserves_tokens_and_reconciles_usage_event():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.TOKEN_USAGE)
        service = LLMQuotaService(store=MemoryStore())

        reservation = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="request-token",
            prompt_messages=[{"role": "user", "content": "abc"}],
        )

        assert reservation.allowed is True
        assert reservation.reserved_amount >= 50

        service.reconcile(
            db=session,
            reservation=reservation,
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
            source="provider_usage",
            estimated=False,
        )

        snapshot = service.quota_snapshot_for_user(db=session, user=student, model_config=model)
        assert snapshot.remaining_tokens == 70
        assert snapshot.quota_exhausted is False
        assert model.usage_events[0].total_tokens == 30
    finally:
        session.close()


def test_llm_quota_service_reuses_same_request_id_reservation():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        service = LLMQuotaService(store=MemoryStore())

        first = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="same-request",
            prompt_messages=[],
        )
        second = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="same-request",
            prompt_messages=[],
        )

        assert first.allowed is True
        assert second.allowed is True
        assert first.reservation_key == second.reservation_key
        snapshot = service.quota_snapshot_for_user(db=session, user=student, model_config=model)
        assert snapshot.remaining_requests == 1
    finally:
        session.close()


def test_llm_quota_service_reconcile_is_idempotent_for_same_reservation_key():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        service = LLMQuotaService(store=MemoryStore())

        reservation = service.check_and_reserve(
            db=session,
            user=student,
            model_config=model,
            request_id="same-usage-request",
            prompt_messages=[],
        )

        assert reservation.allowed is True
        first_event = service.reconcile(
            db=session,
            reservation=reservation,
            source="request_count",
            estimated=False,
        )
        second_event = service.reconcile(
            db=session,
            reservation=reservation,
            source="request_count",
            estimated=False,
        )

        events = session.query(LLMUsageEvent).all()
        assert first_event.id == second_event.id
        assert len(events) == 1
    finally:
        session.close()


def test_llm_quota_service_rejects_reuse_of_reconciled_request_id():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        service = LLMQuotaService(store=MemoryStore())

        reservation = service.check_and_reserve(
            db=session, user=student, model_config=model, request_id="done-request", prompt_messages=[]
        )
        assert reservation.allowed is True
        service.reconcile(db=session, reservation=reservation, source="request_count", estimated=False)

        reused = service.check_and_reserve(
            db=session, user=student, model_config=model, request_id="done-request", prompt_messages=[]
        )

        assert isinstance(reused, QuotaDenied)
        assert reused.reason == "request_id_reused"
        snapshot = service.quota_snapshot_for_user(db=session, user=student, model_config=model)
        assert snapshot.remaining_requests == 1
    finally:
        session.close()


def test_llm_quota_service_released_request_id_is_charged_again_on_retry():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        service = LLMQuotaService(store=MemoryStore())

        first = service.check_and_reserve(
            db=session, user=student, model_config=model, request_id="retry-request", prompt_messages=[]
        )
        service.release(first)
        retry = service.check_and_reserve(
            db=session, user=student, model_config=model, request_id="retry-request", prompt_messages=[]
        )

        assert retry.allowed is True
        snapshot = service.quota_snapshot_for_user(db=session, user=student, model_config=model)
        assert snapshot.remaining_requests == 1
    finally:
        session.close()


def test_llm_quota_service_request_id_reservation_is_scoped_per_user():
    session_factory = _build_session_factory()
    session = session_factory()
    try:
        student = _create_student(session)
        other = User(
            username="student2",
            student_no="20260002",
            full_name="学生2",
            role=UserRole.STUDENT,
            password_hash="fake-hash",
            must_change_password=False,
            is_active=True,
        )
        session.add(other)
        session.commit()
        model, _policy = _create_model(session, billing_mode=QuotaBillingMode.REQUEST_COUNT)
        service = LLMQuotaService(store=MemoryStore())

        first = service.check_and_reserve(
            db=session, user=student, model_config=model, request_id="shared-id", prompt_messages=[]
        )
        second = service.check_and_reserve(
            db=session, user=other, model_config=model, request_id="shared-id", prompt_messages=[]
        )

        assert first.reservation_key != second.reservation_key
        other_snapshot = service.quota_snapshot_for_user(db=session, user=other, model_config=model)
        assert other_snapshot.remaining_requests == 1
    finally:
        session.close()

@pytest.mark.parametrize("billing_mode", [QuotaBillingMode.REQUEST_COUNT, QuotaBillingMode.TOKEN_USAGE])
def test_paid_reconcile_without_reservation_does_not_create_usage(billing_mode):
    with _build_session_factory()() as db:
        student = _create_student(db)
        model, _ = _create_model(db, billing_mode=billing_mode)
        store = MemoryStore()
        service = LLMQuotaService(store=store)
        reservation = service.check_and_reserve(
            db=db, user=student, model_config=model, request_id="lost", prompt_messages=[],
        )
        assert reservation.allowed
        store._quota_reservations.pop(reservation.reservation_key)
        with pytest.raises(QuotaSettlementError, match="refused"):
            service.record_usage_event(db=db, reservation=reservation, source="provider_usage", user_id=student.id)
        assert db.query(LLMUsageEvent).count() == 0


def test_free_local_reconcile_needs_no_quota_reservation():
    with _build_session_factory()() as db:
        student = _create_student(db)
        model, _ = _create_model(db, billing_mode=QuotaBillingMode.FREE_LOCAL)
        service = LLMQuotaService(store=MemoryStore())
        reservation = service.check_and_reserve(
            db=db, user=student, model_config=model, request_id="free", prompt_messages=[],
        )
        event = service.record_usage_event(db=db, reservation=reservation, source="local", user_id=student.id)
        assert event.request_count == 0
        assert db.query(LLMUsageEvent).count() == 1


def test_real_redis_quota_settlement_is_atomic_and_refuses_missing_state():
    url = os.environ.get("STUDYAGENT_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set STUDYAGENT_TEST_REDIS_URL to an isolated Redis instance")
    prefix = f"qa-quota-{uuid4().hex}"
    store = RedisStore(url, prefix)
    counter = QuotaCounterKey("daily", 100)
    try:
        assert store.reserve_quota([counter], "reservation", amount=20, ttl_seconds=60).allowed
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: store.reconcile_quota("reservation", 12), range(16)))
        assert all(item.allowed and item.amount == 12 for item in outcomes)
        assert store.quota_snapshot([counter])[0].used == 12
        assert not store.reconcile_quota("reservation", 11).allowed
        assert 0 < store.client.ttl(store._key("reservation")) <= 60
        store.release_quota("reservation")
        assert store.quota_snapshot([counter])[0].used == 12

        assert store.reserve_quota([counter], "lost-reservation", amount=5, ttl_seconds=60).allowed
        store.delete("lost-reservation")
        assert not store.reconcile_quota("lost-reservation", 2).allowed
        assert store.quota_snapshot([counter])[0].used == 17

        assert store.reserve_quota([counter], "lost-counter", amount=20, ttl_seconds=60).allowed
        store.delete(counter.key)
        assert not store.reconcile_quota("lost-counter", 12).allowed
        assert not store.client.exists(store._key(counter.key))
        assert not store.reconcile_quota("reservation", 12).allowed

        race_counter = QuotaCounterKey("race", 100)
        assert store.reserve_quota([race_counter], "race-reservation", amount=20, ttl_seconds=60).allowed
        with ThreadPoolExecutor(max_workers=2) as pool:
            refund = pool.submit(store.release_quota, "race-reservation")
            settle = pool.submit(store.reconcile_quota, "race-reservation", 12)
            refund.result()
            settled = settle.result()
        assert store.quota_snapshot([race_counter])[0].used == (12 if settled.allowed else 0)
    finally:
        owned_keys = list(store.client.scan_iter(match=f"{prefix}:*"))
        if owned_keys:
            store.client.delete(*owned_keys)
        store.client.close()
