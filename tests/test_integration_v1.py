"""Frozen interoperability fixtures and isolated application-level checks."""

import asyncio
import base64
import io
import json
import math
import os
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.config import get_settings
from backend.database import Base, get_db
from backend.models.conversation import (
    Conversation,
    GuidanceStage,
    Message,
    MessageRole,
)
from backend.models.integration import execute, migrate, one
from backend.models.user import CampusIdentity, User, UserRole
from backend.routers import auth, chat
from backend.routers import integration as router
from backend.security import decode_token
from backend.services import auth_service as auth_module
from backend.services import integration_protocol as w
from backend.services import integration_receipts as receipts
from backend.services import integration_search as search
from backend.services import integration_service as service
from backend.services.auth_service import auth_service
from backend.services.integration_identity import (
    identity,
    login_claims,
    resolve,
)
from backend.services.socratic_service import socratic_service
from backend.services.store_service import MemoryStore, RedisStore

FIX = Path(__file__).parent / "fixtures"
CASES = json.loads((FIX / "integration_v1.json").read_bytes())
MS = 1800000000123
ORIGIN = "http://127.0.0.1:18080"
BROWSER = {"X-Campus-Request": "1", "Origin": ORIGIN, "X-StudyAgent-Entry": "gateway"}
V1 = router.V1


@pytest.mark.parametrize("name,data", CASES)
def test_frozen_objects(name, data):
    assert w.validate(name, w.parse(w.jcs(data).encode())) == data
    if isinstance(data, dict):
        with pytest.raises(w.Fault):
            w.validate(name, dict(data, unexpected=None))


def test_vectors_and_files():
    assert len(CASES) == 58
    assert (
        w.sha((FIX / "integration_v1.schema.json").read_bytes())
        == "6689145cd340f6debec130066a50f114677cf6b96bbabee1674dac88fd00a4f4"
    )
    assert (
        w.sha((FIX / "integration_v1.json").read_bytes())
        == "6ff5f7cc975004c944318e6d68b75172c09de729593aa0fae891100fc52c6b20"
    )
    assert w.SCHEMA == json.loads((FIX / "integration_v1.schema.json").read_bytes())
    w.Draft202012Validator.check_schema(w.SCHEMA)
    assert w.sha(search.MANIFEST) == "a46938d8a941d7107f7be36a6b0b4c0b86caff14ff9092692552b3850c48a4b3"
    first = CASES[0][1]
    raw = w.jcs(first).encode()
    created = dict(CASES)["Created"]
    nonce = w.encode(bytes(32))
    key = bytes([4]) * 32
    assert w.sha(raw) == "684817f01bb4450585b7c8b1fa67fc0c1b91c6389a5eae02ec76857ce78ecb4d"
    assert (
        w.signature(key, "edusimu", "hsp", MS // 1000, nonce, w.HANDOFF, raw)
        == "27bd6c679d97927819bba71046d2df1a9f8082b759ae82f62b4ec2b20b05b433"
    )
    proof = w.prf(
        bytes([2]) * 32, "proof-v1", "edusimu", "hsp", first["nav_id"], MS, w.sha(w.encode(bytes([1]) * 32))
    )
    assert w.sha(proof) == first["proof_hash"]
    ticket = w.prf(
        bytes([3]) * 32, "ticket-v1", "edusimu", "hsp", first["request_id"], first["nav_id"], MS, w.sha(raw)
    )
    assert ticket == created["handoff_id"]
    assert w.sha(ticket) == "b32c7c98deb30cddc7765e0ba96855121fa6157e99d4d1be676c17ae959e04c0"
    assert (
        w.signature(key, "hsp", "edusimu", MS // 1000, nonce, w.HANDOFF, w.jcs(created).encode(), 200, w.sha(raw))
        == "5863051753bf94754f1671d183db8a1666e08e42a5ca29fff5903b7f0501210e"
    )


@pytest.mark.parametrize(
    "raw",
    ['{"v":1,"v":2}', "NaN", "[Infinity]", "[1e999]", '"\\ud801"', '"\\u0000"', "9007199254740992", '"e\\u0301"'],
)
def test_bad_json(raw):
    with pytest.raises(w.Fault):
        w.parse(raw)


@pytest.mark.parametrize(
    "address",
    [
        "//evil",
        "/studyagent/student?c=1&c=1",
        "/studyagent/student?c=%31",
        "/physics/app?module=wrong&next=http://evil",
        "/physics/app?trial=x&practice=y",
        "/physics/app?module=bank&search=abc",
        "/physics/app?module=wrong#q-../bad",
        "/edusimu/animations/2?x=3",
        "/studyagent/student?c=1#msg-3#msg-4",
        "/physics/app?start_question=x",
    ],
)
def test_paths(address):
    with pytest.raises(w.Fault):
        w.path(address, True)


def test_rejected_fields():
    values = dict(CASES)
    for name, value in [
        ("Context", {"context": CASES[3][1]["context"]}),
        ("Date", "2026-02-29"),
        ("Code", "K.PEP2019.X"),
        ("Int", 1.0),
        ("Int", True),
        ("Int", 0),
        ("Opaque", "x" * 43),
        ("Id", "x\n"),
        ("Create", dict(CASES[0][1], epoch_hash=None)),
        ("Create", dict(CASES[0][1], nav_id=str(uuid4()))),
        ("Create", dict(CASES[0][1], identity=CASES[1][1]["identity"])),
        ("Check", dict(values["Check"], version="q:1")),
        ("Consumed", dict(values["Consumed"], session={})),
        ("TrialResult", dict(values["TrialResult"], trial=dict(values["TrialResult"]["trial"], outcome="wrong"))),
        ("Shown", dict(values["Shown"], sample_id=None)),
        ("Identity", dict(values["Identity"], campus_school_id=None)),
    ]:
        with pytest.raises(w.Fault):
            w.validate(name, value)
    for name, obj in CASES:
        if w.DEFS[name].get("required"):
            bad = deepcopy(obj)
            bad.pop(w.DEFS[name]["required"][0])
            with pytest.raises(w.Fault):
                w.validate(name, bad)


@pytest.mark.parametrize("prior", [True, False])
def test_migration(tmp_path, prior):
    engine = create_engine("sqlite:///" + str(tmp_path / "isolate.db"))
    if prior:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE sentinel(x INTEGER)")
            conn.exec_driver_sql("INSERT INTO sentinel VALUES(7)")
    before = None
    for i in range(2):
        assert migrate(engine) == {"tables": 14, "foreign_key_check": [], "integrity_check": "ok"}
        with engine.connect() as conn:
            schema = conn.exec_driver_sql("SELECT name,sql FROM sqlite_master ORDER BY name").all()
            if i:
                assert schema == before
            before = schema
            if prior:
                assert conn.exec_driver_sql("SELECT * FROM sentinel").scalar() == 7
    engine.dispose()


def test_migration_aborts_on_drift(tmp_path):
    e = create_engine("sqlite:///" + str(tmp_path / "bad.db"))
    with e.begin() as c:
        c.exec_driver_sql("CREATE TABLE integration_image(bad integer)")
    with pytest.raises(RuntimeError):
        migrate(e)
    with e.connect() as c:
        assert c.exec_driver_sql("SELECT name FROM sqlite_master").scalars().all() == ["integration_image"]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for k, v in dict(
        ALLOW_INTRANET_HTTP="1",
        HTTP_ORIGINS=ORIGIN,
        ENABLED="1",
        RECOMMENDATIONS_ENABLED="1",
        HANDOFF_ENABLED="1",
        RECEIPTS_ENABLED="1",
        CAMPUS_BRIDGE_ENABLED="1",
        USER_KEYS="*",
        PUBLIC_ORIGIN=ORIGIN,
        SCHOOL_ID="demo",
        LOCAL_KEY=w.encode(bytes([3]) * 32),
        HSP_STUDYAGENT_KEY=w.encode(bytes([4]) * 32),
        EDUSIMU_STUDYAGENT_KEY=w.encode(bytes([5]) * 32),
        IDENTITY_FILE="",
    ).items():
        monkeypatch.setenv("INTEGRATION_" + k, v)
    settings = get_settings()
    monkeypatch.setattr(settings, "campus_sso_school_id", "school1")
    monkeypatch.setattr(settings, "oidc_issuer", "https://id.example.test/r")
    monkeypatch.setattr(settings, "oidc_redirect_uri", ORIGIN + "/studyagent/api/auth/oidc/callback")
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr("backend.services.auth_service.store", MemoryStore())
    engine = create_engine(
        "sqlite:///" + str(tmp_path / "school.db"),
        connect_args={"check_same_thread": False, "timeout": 0.25},
        hide_parameters=True,
    )
    Base.metadata.create_all(engine)
    migrate(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(receipts, "SessionLocal", Session)
    monkeypatch.setattr(search, "SessionLocal", Session)
    with Session.begin() as db:
        for i in (1, 2):
            db.add(
                User(
                    id=i,
                    username=f"user{i}",
                    full_name="合成用户",
                    role=UserRole.STUDENT,
                    password_hash="never-used",
                    grade=3,
                )
            )
            db.flush()
            db.add(CampusIdentity(school_id="school1", external_id=f"ext{i}", number=str(i), user_id=i))
            execute(
                db,
                "INSERT INTO integration_oidc_binding VALUES('demo',:iss,:sub,:u)",
                iss=settings.oidc_issuer,
                sub=f"s{i}",
                u=i,
            )
    app = FastAPI()
    app.add_middleware(router.Boundary)
    app.add_exception_handler(w.Fault, router.failure)
    for r in (router.router, chat.router, auth.router):
        app.include_router(r)

    def override():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = override
    checks = []

    async def remote(peer, op, body, result):
        with engine.connect() as c:
            c.exec_driver_sql("BEGIN IMMEDIATE")
            c.rollback()
        checks.append((peer, op, body))
        assert op == "contexts/check"
        w.validate("Check", body)
        return {"allowed": True}

    monkeypatch.setattr(w, "call", remote)
    with TestClient(app, client=("127.0.0.1", 28002), base_url=ORIGIN) as client:
        yield client, Session, checks
    engine.dispose()


def create(campus=True, es=False):
    a = deepcopy(CASES[5 if es else 3][1])
    a["request_id"] = a["nav_id"] = str(uuid4())
    a["issued_ms"] = w.now()
    if campus:
        a.update(
            identity=identity("campus", "ext1"),
            proof_hash=w.sha(PROOF),
            epoch_hash=w.sha(EPOCH),
            proof_expires_ms=a["issued_ms"] + 120000,
        )
    if not es:
        a["context"]["private"].update(analysis_md="禁止出站的合成解析", rubric_md="绝密评分点")
    return a


PROOF = w.opaque()
EPOCH = w.opaque()


def send(client, a):
    raw = w.jcs(a).encode()
    h = w.headers(a["source_app"], w.APP, w.HANDOFF, raw, w.opaque())
    return client.post(w.HANDOFF, headers=h, content=raw)


def consume(client, a, created, *, proof=True, token=None):
    h = BROWSER.copy()
    if token:
        h["Authorization"] = "Bearer " + token
    if proof:
        h["Cookie"] = f"{service.EPOCH}={EPOCH}; {service.PREFIX}{a['nav_id']}={PROOF}"
    return client.post(
        V1 + "/handoffs/" + created["handoff_id"] + "/consume",
        headers=h,
        json=dict(nav_id=a["nav_id"], consume_id=a["nav_id"], target_path=w.STUDENT, return_to=a["return_to"]),
    )


def exchange(lab, es=False):
    client, _, _ = lab
    a = create(es=es)
    created = send(client, a)
    assert created.status_code == 200, created.text
    result = consume(client, a, created.json())
    assert result.status_code == 200, result.text
    return a, created.json(), result.json()


def test_transport_and_nonce(lab):
    c, Session, _ = lab
    a = create()
    raw = w.jcs(a).encode()
    h = w.headers("hsp", w.APP, w.HANDOFF, raw, w.opaque())
    for bad in (dict(h, Origin=ORIGIN), dict(h, Cookie="abc=x"), dict(h, **{"X-Forwarded-For": "127.0.0.1"})):
        assert c.post(w.HANDOFF, headers=bad, content=raw).status_code == 404
    for url in (w.HANDOFF + "/", w.HANDOFF + "?x=1", "/studyagent" + w.HANDOFF, "/api/internal/v1/unknown"):
        assert c.post(url, headers=h, content=raw).status_code == 404
    assert c.post(w.HANDOFF, headers=h, content=raw + b" ").json()["error"] == "bad_signature"
    resp = c.post(w.HANDOFF, headers=h, content=raw)
    assert resp.status_code == 200
    sig = w.signature(
        w.key("HSP_STUDYAGENT_KEY"),
        w.APP,
        "hsp",
        resp.headers["X-Integration-Time"],
        h["X-Integration-Nonce"],
        w.HANDOFF,
        resp.content,
        200,
        w.sha(raw),
    )
    assert sig == resp.headers["X-Integration-Signature"]
    assert c.post(w.HANDOFF, headers=h, content=raw).json()["error"] == "nonce_replayed"
    assert send(c, a).json() == resp.json()
    a["context"]["stem_md"] = "不同题"
    assert send(c, a).json()["error"] == "idempotency_conflict"
    h["X-Integration-Time"] = str(w.now() // 1000 - 61)
    assert c.post(w.HANDOFF, headers=h, content=raw).json()["error"] == "clock_skew"
    with Session() as db:
        assert db.query(Conversation).count() == 0


@pytest.mark.parametrize("es", [True, False])
def test_exchange_replay_public_and_recheck(lab, es, monkeypatch):
    c, Session, checks = lab
    a, created, result = exchange(lab, es)
    tokens = result["session"]
    claims = decode_token(tokens["access_token"])
    assert claims["integration_auth"] == "campus" and claims["local_user_id"] == 1
    assert consume(c, a, created, token=tokens["access_token"]).json() == dict(result, session=None)
    headers = dict(BROWSER, Authorization="Bearer " + tokens["access_token"])
    route = V1 + "/conversations/1/context"
    resp = c.get(route, headers=headers)
    assert resp.status_code == 200, resp.text
    w.validate("Context", resp.json())
    assert "private" not in resp.text and "合成解析" not in resp.text
    assert len(checks) == 3
    assert c.get(route, headers=dict(headers, Origin="https://evil")).status_code == 403
    assert (
        c.get(route, headers=dict(headers, Cookie=f"{service.EPOCH}={EPOCH}; {service.EPOCH}={EPOCH}")).status_code
        == 400
    )
    assert c.put(V1 + "/preference", headers=headers, json={"auto_expand": True}).json() == {"auto_expand": True}
    assert c.get(V1 + "/config", headers=headers).json()["auto_expand"]
    refreshed = c.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    assert decode_token(refreshed.json()["access_token"])["integration_sub"] == "ext1"
    with Session() as db:
        assert db.query(Conversation).count() == 1
        row = one(db, "SELECT * FROM integration_handoff")
        assert row["payload_json"] is None and row["proof_hash"] is None and row["epoch_hash"] is None
        assert json.loads(row["result_json"])["session"] is None
        assert db.query(Message).count() == 0

    async def withdrawn(*args):
        raise w.Fault("resource_withdrawn")

    monkeypatch.setattr(w, "call", withdrawn)
    assert c.get(route, headers=headers).status_code == 410
    assert consume(c, a, created).status_code == 401


def test_plain_http_reads_require_trusted_entry_fixed_header_and_owner(lab):
    c, Session, _ = lab
    a, _, result = exchange(lab)
    headers = {"X-Campus-Request": "1", "Authorization": "Bearer " + result["session"]["access_token"]}
    gateway = {**headers, "X-StudyAgent-Entry": "gateway"}
    config = V1 + "/config"
    nav = V1 + "/navigation/" + a["nav_id"]
    context = V1 + "/conversations/1/context"
    for path in (config, nav, context, router.HINT + "/clock"):
        assert c.get(path, headers=headers).status_code == 200
        assert c.get(path, headers=gateway).status_code == 200
        assert c.get(path, headers={"X-Campus-Request": "1"}).status_code == 401
        for bad in (
            {"Authorization": headers["Authorization"]},
            {**gateway, "X-StudyAgent-Entry": "direct"},
            {**gateway, "Origin": "https://wrong.test", "Sec-Fetch-Site": "same-origin"},
            {**gateway, "Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
            {**gateway, "Sec-Fetch-Site": "same-site"},
            [*gateway.items(), ("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site")],
        ):
            denied = c.get(path, headers=bad)
            assert denied.status_code == 403 and denied.json()["error"] == "origin_denied"
    assert c.get(config, headers={**gateway, "Sec-Fetch-Site": "same-origin"}).status_code == 200
    with TestClient(c.app, client=("172.18.0.2", 8000), base_url=ORIGIN) as proxy:
        assert proxy.get(config, headers=headers).status_code == 403
        assert proxy.get(config, headers=gateway).status_code == 200
    with TestClient(c.app, client=("192.0.2.1", 8000), base_url=ORIGIN) as outside:
        for h in (headers, gateway):
            assert outside.get(config, headers=h).status_code == 403
    for method, path in (("PUT", V1 + "/preference"), ("POST", V1 + "/open")):
        for h in (gateway, {**gateway, "Sec-Fetch-Site": "same-origin"}):
            assert c.request(method, path, headers=h, json={}).json()["error"] == "origin_denied"
    with Session() as db:
        other = auth_service.issue_token_pair(db.get(User, 2), **login_claims("campus", "ext2"))
    for path in (nav, context):
        assert c.get(path, headers=dict(gateway, Authorization="Bearer " + other["access_token"])).status_code == 404


def test_expiry_and_failure_after_commit(lab, monkeypatch):
    c, Session, _ = lab
    a = create()
    created = send(c, a).json()
    calls = []

    def failed(*args, **kwargs):
        calls.append(kwargs["family_id"])
        with Session() as db:
            assert one(db, "SELECT consumed_ms FROM integration_handoff")["consumed_ms"]
        raise RuntimeError()

    monkeypatch.setattr(auth_service, "issue_token_pair", failed)
    assert consume(c, a, created).status_code == 401
    assert consume(c, a, created).status_code == 401
    assert len(calls) == 1
    with Session() as db:
        assert db.query(Conversation).count() == 1


@pytest.fixture(params=[MemoryStore] + ([RedisStore] if os.environ.get("STUDYAGENT_TEST_REDIS_URL") else []))
def delivery_store(request):
    instances = []

    def create_store(cls):
        if issubclass(cls, RedisStore):
            store = cls(os.environ["STUDYAGENT_TEST_REDIS_URL"], f"qa-family-{uuid4().hex}")
        else:
            store = cls()
        instances.append(store)
        return store

    yield request.param, create_store
    for store in instances:
        if isinstance(store, RedisStore):
            keys = list(store.client.scan_iter(match=store._key("*")))
            if keys:
                store.client.delete(*keys)
            store.client.close()


@pytest.mark.parametrize("step", ["refresh", "members", "access", "publish", "lost_ack"])
def test_failed_delivery_quarantines_family_and_retries_only_cleanup(lab, monkeypatch, step, delivery_store):
    c, Session, _ = lab
    a = create()
    created = send(c, a).json()
    staged = []
    signed = {}

    def capture(kind, sign):
        def remember(*args, **kwargs):
            token, jti = sign(*args, **kwargs)
            signed[kind] = token
            return token, jti

        return remember

    for kind in ("access", "refresh"):
        name = f"create_{kind}_token"
        monkeypatch.setattr(auth_module, name, capture(kind, getattr(auth_module, name)))

    backend, make_store = delivery_store

    class UnreliableStore(backend):
        failing = True

        def checkpoint(self, operation):
            if not self.failing:
                return
            with Session() as db:
                row = one(db, "SELECT * FROM integration_family_cleanup")
                assert row and row["user_id"] == 1
                staged.append(row)
                assert one(db, "SELECT consumed_ms FROM integration_handoff")["consumed_ms"]
            if operation != "lost_ack":
                assert not auth_service.is_current_family(1, row["family_id"])
            if operation == step:
                raise OSError("store unavailable")

        def set(self, key, value, ttl_seconds=None):
            super().set(key, value, ttl_seconds)
            self.checkpoint("refresh" if key.startswith("refresh:") else "access")

        def sadd(self, key, value):
            super().sadd(key, value)
            self.checkpoint("members")

        def publish_family(self, *args):
            self.checkpoint("publish")
            published = super().publish_family(*args)
            self.checkpoint("lost_ack")
            return published

        def delete_if_equal(self, key, expected):
            if self.failing:
                raise OSError("cleanup unavailable")
            super().delete_if_equal(key, expected)

    store = make_store(UnreliableStore)
    monkeypatch.setattr("backend.services.auth_service.store", store)
    assert consume(c, a, created).status_code == 401
    assert len(staged) == ["refresh", "members", "access", "publish", "lost_ack"].index(step) + 1
    failure = staged[0]
    family = failure["family_id"]
    if store.is_distributed:
        with monkeypatch.context() as fallback:
            fallback.setattr(auth_module, "store", MemoryStore())
            asyncio.run(receipts.deliver())
    denied = c.get(V1 + "/config", headers=dict(BROWSER, Authorization="Bearer " + signed["access"]))
    assert denied.status_code == 401
    assert c.post("/api/auth/refresh", json={"refresh_token": signed["refresh"]}).status_code == 401
    with Session() as db:
        assert one(db, "SELECT due_ms FROM integration_family_cleanup")["due_ms"] == 0
        assert auth_service.is_current_family(1, family) == (step == "lost_ack")
        assert not auth_service.is_active_session(db, 1, decode_token(signed["access"]))
        ticket = one(db, "SELECT * FROM integration_handoff")
        assert ticket["consumed_ms"] and json.loads(ticket["result_json"])["session"] is None
        assert all(ticket[k] is None for k in ("proof_hash", "epoch_hash", "proof_expires_ms", "payload_json"))
        store.failing = False
        newer = auth_service.issue_token_pair(db.get(User, 1), **login_claims("campus", "ext1"))
    assert consume(c, a, created).status_code == 401
    asyncio.run(receipts.deliver())
    with Session() as db:
        assert not one(db, "SELECT * FROM integration_family_cleanup")
        assert db.query(Conversation).count() == 1
    assert store.get(auth_service._refresh_key(1, family)) is None
    assert store.get(auth_service._access_subject_key(failure["access_jti"])) is None
    assert store.smembers(auth_service._user_families_key(1)) == {decode_token(newer["access_token"])["family_id"]}
    headers = dict(BROWSER, Authorization="Bearer " + newer["access_token"])
    assert c.get(V1 + "/config", headers=headers).status_code == 200
    assert c.post("/api/auth/refresh", json={"refresh_token": newer["refresh_token"]}).status_code == 200


def test_new_login_during_staging_wins_and_expired_reservation_is_reclaimed(lab, monkeypatch, delivery_store):
    c, Session, _ = lab
    a = create()
    created = send(c, a).json()
    backend, make_store = delivery_store
    store = make_store(backend)
    monkeypatch.setattr("backend.services.auth_service.store", store)
    original = store.publish_family
    newer = {}

    def interleave(*args):
        monkeypatch.setattr(store, "publish_family", original)
        with Session() as db:
            newer.update(auth_service.issue_token_pair(db.get(User, 1)))
        return original(*args)

    monkeypatch.setattr(store, "publish_family", interleave)
    assert consume(c, a, created).status_code == 401
    winner = decode_token(newer["access_token"])["family_id"]
    assert auth_service.is_current_family(1, winner)
    assert store.smembers(auth_service._user_families_key(1)) == {winner}
    with Session.begin() as db:
        assert not one(db, "SELECT * FROM integration_family_cleanup")
        execute(
            db, "INSERT INTO integration_family_cleanup VALUES('abandoned',1,'unused',:scope,:d)",
            scope=auth_service.family_store_scope(), d=w.now() + 120000,
        )
    store.set(auth_service._refresh_key(1, "abandoned"), "old")
    asyncio.run(receipts.deliver())
    assert store.get(auth_service._refresh_key(1, "abandoned")) == "old"
    monkeypatch.setattr(service, "now", lambda: w.now() + 121000)
    asyncio.run(receipts.deliver())
    assert store.get(auth_service._refresh_key(1, "abandoned")) is None
    assert auth_service.is_current_family(1, winner)


@pytest.mark.parametrize("age,status", [(119999, 200), (120000, 401), (299999, 401), (300000, 410)])
def test_proof_boundaries(lab, monkeypatch, age, status):
    c, _, _ = lab
    a = create()
    created = send(c, a).json()
    monkeypatch.setattr(service, "now", lambda: a["issued_ms"] + age)
    assert consume(c, a, created).status_code == status


def test_binding_and_filename(lab, tmp_path, monkeypatch):
    c, Session, _ = lab
    filename = tmp_path / "identities.json"
    h = dict(CASES)["IdentityFile"]
    filename.write_text(w.jcs(h))
    filename.chmod(0o600)
    monkeypatch.setenv("INTEGRATION_IDENTITY_FILE", str(filename))
    with Session() as db:
        i = identity("campus", "ext1")
        assert resolve(db, i)[0].id == 1
        for bad in (
            dict(i, school_id="foreign"),
            dict(i, expected_subject="s2", oidc_issuer=h["issuer"]),
            dict(i, expected_user_key=str(uuid4())),
        ):
            with pytest.raises(w.Fault):
                resolve(db, bad)
        filename.chmod(0o644)
        with pytest.raises(w.Fault):
            resolve(db, i)
        filename.unlink()
        with pytest.raises(w.Fault):
            resolve(db, dict(i, expected_user_key=str(uuid4())))


@pytest.mark.parametrize("with_origin", [True, False])
def test_image_projection_and_auth(lab, with_origin):
    c, Session, checks = lab
    a = create()
    stream = io.BytesIO()
    Image.new("RGB", (4, 3)).save(stream, "PNG")
    raw = stream.getvalue()
    image = dict(asset_id="img1", mime="image/png", sha256=w.sha(raw), data_b64=base64.b64encode(raw).decode())
    a["context"].update(stem_md="![题图](asset:img1)", images=[image])
    created = send(c, a)
    assert created.status_code == 200, created.text
    result = consume(c, a, created.json()).json()
    headers = dict(BROWSER, Authorization="Bearer " + result["session"]["access_token"])
    if not with_origin:
        del headers["Origin"]
    prefix = V1 + "/conversations/1"
    assert c.get(prefix + "/context", headers=headers).json()["context"]["images"] == [
        dict(asset_id="img1", mime="image/png")
    ]
    assert c.get(prefix + "/images/img1", headers={"X-Campus-Request": "1"}).status_code == 401
    headers["If-Match"] = '"' + a["nav_id"] + '"'
    assert c.get(prefix + "/images/img1", headers={**headers, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.get(prefix + "/images/img1", headers=headers).content.startswith(b"\x89PNG")
    image["sha256"] = "0" * 64
    with pytest.raises(w.Fault):
        service.project(a)
    assert len(checks) == 3


@pytest.mark.parametrize("background", [False, True])
def test_sse_privacy_shown_and_outbox(lab, monkeypatch, background):
    c, Session, checks = lab
    a, _, result = exchange(lab)
    headers = dict(BROWSER, Authorization="Bearer " + result["session"]["access_token"])

    async def stream(messages, fallback_text, **kwargs):
        assert "合成题面" in str(messages)
        assert "禁止出站" not in str(messages) and "绝密" not in str(messages)
        for word in ["你觉得", "正确答", "案是", " A", "禁止出站的合成解析"]:
            yield word

    async def academic(**kwargs):
        return "academic"

    monkeypatch.setattr(chat.llm_service, "stream_response", stream)
    monkeypatch.setattr(chat.intent_classify_service, "classify_topic", academic)
    monkeypatch.setattr(chat.rag_service, "retrieve", lambda *a, **kw: chat.RetrievalResult(context="", chunks=[]))
    payload = dict(subject="物理", message="如何判断牛顿第二定律中的加速度方向？", conversation_id=1)
    if background:
        payload["request_id"] = str(uuid4())
    assert c.post("/api/chat/stream", json=payload, headers=headers).status_code == 409
    headers["If-Match"] = c.get(V1 + "/conversations/1/context", headers=headers).headers["ETag"]
    clock = c.get("/api/chat/hints/clock", headers=headers).json()
    response = c.post("/api/chat/stream", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    assert (
        "hint_id" in response.text
        and "正确答" not in response.text
        and "禁止出站" not in response.text
        and "绝密" not in response.text
    ), response.text
    if background:
        replay = c.get("/api/chat/stream/" + payload["request_id"], headers=headers)
        assert replay.status_code == 200 and "hint_id" in replay.text and "合成解析" not in replay.text
    history = c.get("/api/chat/history/1", headers=headers)
    assert "禁止出站" not in history.text
    hint = history.json()["messages"][-1]["hint_id"]
    assert hint and hint in response.text
    shown = dict(
        event_id=str(uuid4()),
        sample_id=clock["sample_id"],
        rtt_ms=20,
        elapsed_ms=100,
        wall_delta_ms=100,
        displayed_wall_ms=w.now(),
    )
    url = "/api/chat/hints/" + hint + "/shown"
    res = c.post(url, headers=headers, json=shown)
    assert res.json()["status"] == "confirmed", res.text
    assert c.post(url, headers=headers, json=shown).json() == res.json()
    assert c.post(url, headers=headers, json=dict(shown, rtt_ms=1)).status_code == 409
    with Session() as db:
        assert one(db, "SELECT sent_ms FROM integration_outbox")["sent_ms"] is None
        assert "禁止出站" not in one(db, "SELECT receipt_json FROM integration_shown")["receipt_json"]

    async def outage(*args):
        raise w.Fault("upstream_timeout")

    monkeypatch.setattr(w, "call", outage)
    asyncio.run(receipts.deliver())
    with Session.begin() as db:
        state = one(db, "SELECT * FROM integration_outbox")
        assert state["attempts"] == 1 and state["sent_ms"] is None and state["last_error"] == "upstream_timeout"
        execute(db, "UPDATE integration_outbox SET next_ms=0")

    async def ack(peer, path, body, name):
        assert path == "hints/shown"
        return dict(event_id=shown["event_id"], revision=1, applied=True)

    monkeypatch.setattr(w, "call", ack)
    asyncio.run(receipts.deliver())
    with Session() as db:
        assert one(db, "SELECT sent_ms FROM integration_outbox")["sent_ms"]
        assert receipts.correct(db, shown["event_id"], 1, sample_id=clock["sample_id"]) == 1
        execute(db, "UPDATE integration_clock SET server_ms=server_ms+60000")
        db.commit()
        assert receipts.correct(db, shown["event_id"], 1, sample_id=clock["sample_id"]) == 2
        state = one(db, "SELECT * FROM integration_outbox")
        assert state["sent_ms"] is None and state["revision"] == 2
        assert one(db, "SELECT evidence_json FROM integration_shown")["evidence_json"] == w.jcs(shown)
        assert one(db, "SELECT count(*) n FROM audit_logs WHERE action='integration_clock_correction'")["n"] == 1
        with pytest.raises(w.Fault):
            receipts.correct(db, shown["event_id"], 1, sample_id=clock["sample_id"])
    assert c.post(url, headers=headers, json=shown).json()["status"] == "pending"


def test_time_evidence():
    e = dict(CASES)["Shown"]
    midnight = int(datetime(2026, 1, 1, tzinfo=receipts.ZONE).timestamp() * 1000)
    assert receipts.interval(MS, MS + 3100, MS, e) == (MS + 1000, MS + 3020, "2027-01-15")
    assert receipts.interval(midnight - 5000, midnight + 1000, midnight - 2000, e)[-1] is None
    for bad in (dict(e, rtt_ms=2001), dict(e, elapsed_ms=300001), dict(e, wall_delta_ms=9999)):
        assert receipts.interval(MS, MS + 10000, MS, bad) == (MS, MS + 10000, None)
    assert receipts.interval(10, 9, None, e) == (None, None, None)


def test_gates_and_score(monkeypatch):
    assert search.route("牛顿第二定律")[0]
    for q in ["2+3等于多少", "英语翻译牛顿第二定律", "你好", "为什么", "求导", "历史上的参考系"]:
        assert search.route(q) == ([], [])
    assert search.route("为什么", "牛顿第二定律")[0]
    for cut in (0.82, 0.85):
        for delta in (-0.001, 0, 0.001):
            score = cut + delta
            assert (search.score([1, 0], [score, math.sqrt(1 - score**2)]) >= cut) == (delta >= 0)
    for bad in ([1], [1, 1], [0, 0], [1, math.nan]):
        with pytest.raises(w.Fault):
            search.score([1, 0], bad)
    assert search.threshold("questions") is None
    for kind in search.SIDES:
        assert asyncio.run(search.side(kind, "物理", ["K.PEP2019.R1"], [])) == []
    from backend.config import Settings
    from backend.services.embed_service import EmbedService

    monkeypatch.setattr(search.vector_store_service, "embedder", EmbedService(Settings(EMBEDDING_BACKEND="hash")))
    with pytest.raises(w.Fault):
        search.index("questions", ["test"])


@pytest.mark.parametrize(
    "answer",
    [
        "答案是A",
        "选Ａ",
        "第一项正确",
        "12.5 m/s",
        "是不是示例甲？",
        "绝密评分点",
        "所以v=3",
        "你觉得正确答案是什么？",
        "选甲之后怎么回答？",
        "沿着斜面向上的合力应该怎么画？",
    ],
)
def test_final_step(answer):
    row = dict(private_json=w.jcs(create()["context"]["private"]), public_json=w.jcs(CASES[21][1]["context"]))
    for stage in GuidanceStage:
        text = socratic_service.integration_response(answer, row, stage, "怎样思考", [])
        assert text != answer and "？" in text and "A" not in text


def test_oidc_recovery_consumes_state_before_exchange(lab, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    c, Session, _ = lab
    a = create(campus=False)
    created = send(c, a).json()
    needed = consume(c, a, created, proof=False)
    assert needed.status_code == 401, needed.text
    token = needed.json()["resume"]

    def login(interactive=False):
        result = c.get(
            "/api/auth/oidc/login?resume=" + token + ("&interactive=1" if interactive else ""),
            follow_redirects=False,
        )
        assert result.status_code == 303, result.text
        return {k: v[0] for k, v in parse_qs(urlsplit(result.headers["location"]).query).items()}

    # A flow cookie is scoped to the public prefix, stripped by the gateway.
    c.cookies.set(service.FLOW, c.cookies.get(service.FLOW), path="/")
    silent = login()
    assert silent["prompt"] == "none" and silent["code_challenge_method"] == "S256"
    path = "/api/auth/oidc/callback"
    query = dict(error="login_required", state=silent["state"])
    response = c.get(path, params=query)
    assert response.status_code == 200 and "interactive=1" in response.text
    assert c.get(path, params=query).status_code == 400
    interactive = login(True)
    assert interactive["nonce"] != silent["nonce"] and interactive["prompt"] == "login"

    def exchange_code(code, verifier, **kwargs):
        assert kwargs["expected_nonce"] == interactive["nonce"]
        with Session() as db:
            assert one(db, "SELECT state_hash FROM integration_flow")["state_hash"] is None
        return {"sub": "s1"}, "synthetic"

    monkeypatch.setattr(auth.oidc_service, "exchange_code_for_claims", exchange_code)
    result = c.get(path, params=dict(state=interactive["state"], code="synthetic"))
    assert result.status_code == 200 and created["handoff_id"] in result.text, result.text
    assert c.get(path, params=dict(state=interactive["state"], code="synthetic")).status_code == 400


def test_concurrent_consume_has_one_winner(lab, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    c, Session, _ = lab
    a = create()
    created = send(c, a).json()
    waiting = Barrier(2)

    async def check(*args):
        await asyncio.to_thread(waiting.wait, 5)
        return {"allowed": True}

    monkeypatch.setattr(w, "call", check)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: consume(c, a, created), range(2)))
    assert sorted(x.status_code for x in results) == [200, 409]
    with Session() as db:
        assert db.query(Conversation).count() == 1


def test_open_freezes_jcs_and_retries(lab, monkeypatch):
    c, Session, _ = lab
    with Session.begin() as db:
        u = db.get(User, 1)
        issued = auth_service.issue_token_pair(u, **login_claims("campus", "ext1"))
        conv = Conversation(subject="物理", student_id=1)
        db.add(conv)
        db.flush()
        for role, content in [
            (MessageRole.USER, "牛顿第二定律中的加速度怎么求"),
            (MessageRole.ASSISTANT, "先看哪个物体？"),
        ]:
            db.add(Message(role=role, content=content, turn_index=1, conversation_id=conv.id))
    headers = dict(BROWSER, Authorization="Bearer " + issued["access_token"], Cookie=service.EPOCH + "=" + EPOCH)

    async def reco(*a):
        return dict(CASES)["Cards"]

    calls = []

    async def remote(peer, op, body, result):
        with Session() as db:
            execute(db, "BEGIN IMMEDIATE")
            db.rollback()
        calls.append(body)
        return dict(handoff_id=PROOF, expires_at=json.loads(body)["issued_ms"] + 300000)

    monkeypatch.setattr(search, "recommend", reco)
    monkeypatch.setattr(w, "call", remote)
    body = dict(
        request_id=str(uuid4()),
        source=dict(kind="chat", conversation_id=1, message_id=2),
        target=CASES[1][1]["target"],
        return_to="/studyagent/student?c=1#msg-2",
    )
    url = V1 + "/open"
    result = c.post(url, json=body, headers=headers)
    assert result.status_code == 200, result.text
    assert service.PREFIX + result.json()["nav_id"] in result.headers["set-cookie"]
    assert c.post(url, json=dict(body, parent_id=None), headers=headers).json() == result.json()
    assert len(calls) == 2 and calls[0] == calls[1] and PROOF not in calls[0] and EPOCH not in calls[0]
    assert c.post(url, json=dict(body, return_to="/studyagent/student?c=1"), headers=headers).status_code == 409
    assert (
        c.get(V1 + "/navigation/" + result.json()["nav_id"], headers=headers).json()["return_to"]
        == body["return_to"]
    )


@pytest.mark.parametrize(
    "bad",
    [
        "http://example.test:80",
        "http://127.1:8080",
        "http://127.0.0.1:8080/",
        "http://169.254.1.1:80",
        "http://8.8.8.8:80",
        "http://user@127.0.0.1:80",
        "http://127.0.0.1:80#frag",
    ],
)
def test_origin_whitelist(monkeypatch, bad):
    monkeypatch.setenv("INTEGRATION_ALLOW_INTRANET_HTTP", "1")
    monkeypatch.setenv("INTEGRATION_HTTP_ORIGINS", bad + "," + ORIGIN)
    assert w.origin(ORIGIN, True) == ORIGIN
    with pytest.raises(w.Fault):
        w.origin(bad, True)


def test_real_chroma_two_collections(tmp_path, monkeypatch):
    from backend.config import Settings
    from backend.services.vector_store_service import VectorStoreService

    class Synthetic:
        def embed_texts(self, texts):
            return [[1.0, 0.0, 0.0] for _ in texts]

        def health_snapshot(self):
            return dict(backend="sentence-transformers", loaded=True, model="bge-small-zh-v1.5")

    monkeypatch.setattr(
        search,
        "vector_store_service",
        VectorStoreService(
            Settings(CHROMADB_MODE="persistent", CHROMADB_PATH=str(tmp_path / "index")), Synthetic()
        ),
    )
    monkeypatch.setattr(search, "COLLECTIONS", {})
    monkeypatch.setenv("INTEGRATION_SCHOOL_ID", "demo")
    for kind in search.SIDES:
        card = dict(CASES)[kind.title()][kind][0]
        rid = str(card.get("animation_id", card.get("question_id")))
        row = dict(
            seq=1,
            op="upsert",
            resource_id=rid,
            version=card["version"],
            card=card,
            index_text="质点参考系",
            terms=["参考系"],
        )
        page = dict(items=[row], next_after=1, has_more=False)
        for _ in range(2):
            search.apply_page(kind, page, 0)
        query = (kind, "参考系", card["codes"], ["参考系"], 0.85)
        assert search.candidates(*query) == [dict(resource_id=rid, version=card["version"])]
        assert not search.candidates(kind, "楞次定律", ["K.PEP2019.E2.C02.S01"], ["参考系"], 0.85)
        row.update(seq=2, op="delete", card=None, index_text="", terms=[])
        page["next_after"] = 2
        search.apply_page(kind, page, 1)
        assert search.candidates(*query) == []


def test_reuse_and_stale_generation(lab, monkeypatch):
    client, Session, _ = lab
    first, _, res = exchange(lab)
    token = res["session"]["access_token"]
    headers = dict(BROWSER, Authorization="Bearer " + token)
    second = create()
    second["context"]["attempt"] = dict(status="wrong", answer="B")
    trial = send(client, second)
    assert trial.status_code == 200, trial.text
    result = consume(client, second, trial.json(), token=token)
    assert result.json()["path"] == res["path"] and result.json()["session"] is None
    ctx = client.get(V1 + "/conversations/1/context", headers=headers)
    assert ctx.headers["etag"] == '"' + second["nav_id"] + '"'
    stale = dict(headers, **{"If-Match": '"' + first["nav_id"] + '"'})
    request = {"message": "为什么", "conversation_id": 1, "subject": "物理", "request_id": str(uuid4())}
    assert client.post("/api/chat/stream", json=request, headers=stale).status_code == 409
    with Session.begin() as db:
        assert db.query(Message).count() == 0
        db.get(Conversation, 1).is_archived = True
    assert client.get(V1 + "/conversations/1/context", headers=headers).status_code == 404
    third = create()
    assert consume(client, third, send(client, third).json(), token=token).json()["path"].endswith("?c=2")
    monkeypatch.setenv("INTEGRATION_RECEIPTS_ENABLED", "0")
    assert send(client, create()).json()["error"] == "disabled"


def test_browser_and_transport_boundaries(lab, monkeypatch):
    c, Session, _ = lab
    for headers in ({}, {"Origin": ORIGIN}, {"X-Campus-Request": "1"}, dict(BROWSER, Origin="null")):
        assert c.post(V1 + "/open", headers=headers, json={}).status_code == 403
    monkeypatch.setenv("INTEGRATION_ALLOW_INTRANET_HTTP", "0")
    assert send(c, create()).status_code == 404
    monkeypatch.setenv("INTEGRATION_ALLOW_INTRANET_HTTP", "1")
    a = create()
    a["context"]["private"]["rubric_md"] = "<script>invalid</script>"
    assert send(c, a).status_code == 422
    a = create()
    with Session.begin() as db:
        execute(db, "DELETE FROM integration_oidc_binding")
    denied = consume(c, a, send(c, a).json(), proof=False)
    assert denied.json()["error"] == "identity_unbound" and denied.json()["resume"] is None
    with Session() as db:
        assert one(db, "SELECT count(*) n FROM integration_flow")["n"] == 0


@pytest.mark.parametrize("error", ["time", "nonce", "status", "signature", "body", "digest"])
def test_verify_response_binding(lab, error):
    import httpx

    raw = b'{"allowed":true}'
    nonce = w.opaque()
    route = "/api/internal/v1/contexts/check"
    request_hash = w.sha("request")
    headers = w.headers("hsp", w.APP, route, raw, nonce, 200, request_hash)
    assert w.verify(httpx.Headers(headers), "hsp", route, raw, 200, request_hash, nonce) == nonce
    if error == "time":
        headers["X-Integration-Time"] = str(w.now() // 1000 - 61)
    if error == "signature":
        headers["X-Integration-Signature"] = "0" * 64
    with pytest.raises(w.Fault):
        w.verify(
            httpx.Headers(headers),
            "hsp",
            route,
            raw + b" " if error == "body" else raw,
            500 if error == "status" else 200,
            w.sha("another") if error == "digest" else request_hash,
            w.opaque() if error == "nonce" else nonce,
        )


def test_feed_checkpoint_and_search_revalidation(lab, monkeypatch):
    _, Session, _ = lab
    card = dict(CASES)["Questions"]["questions"][0]
    rid = card["question_id"]
    row = dict(
        seq=1,
        op="upsert",
        resource_id=rid,
        version=card["version"],
        card=card,
        index_text="质点参考系",
        terms=["参考系"],
    )
    pages = []
    requests = []

    async def remote(peer, op, body, result):
        requests.append(op)
        if op == "questions/feed":
            assert body["after"] == 0
            return dict(items=[row], next_after=1, has_more=False)
        assert op == "questions/search" and body["candidates"]
        assert set(body) == {"school_id", "subject", "terms", "codes", "candidates"}
        return dict(questions=[card])

    def apply(kind, page, after):
        pages.append(page)
        if len(pages) == 1:
            raise RuntimeError("interrupted")

    monkeypatch.setattr(w, "call", remote)
    monkeypatch.setenv("INTEGRATION_QUESTION_MIN_COSINE", "0.85")
    monkeypatch.setattr(search, "apply_page", apply)
    for i in range(2):
        asyncio.run(search.sync())
        with Session() as db:
            cursor = one(db, "SELECT * FROM integration_cursor")
            if i == 0:
                assert cursor is None
            else:
                assert cursor["seq"] == 1 and cursor["kind"] == "questions"
    assert pages[0] == pages[1]
    args = ("questions", "私人提问", card["codes"], ["参考系"])
    monkeypatch.setattr(search, "candidates", lambda *a: [])
    assert asyncio.run(search.side(*args)) == [] and "questions/search" not in requests
    monkeypatch.setattr(search, "candidates", lambda *a: [dict(resource_id=rid, version=card["version"])])
    assert asyncio.run(search.side(*args)) == [card]
    monkeypatch.setattr(search, "candidates", lambda *a: [dict(resource_id="other", version=card["version"])])
    assert asyncio.run(search.side(*args)) == []


def test_real_loopback_signed_check_and_tamper(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    secret = bytes([14]) * 32
    requests = []

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["content-length"]))
            nonce = self.headers["X-Integration-Nonce"]
            requests.append(nonce)
            assert self.path == "/api/internal/v1/contexts/check"
            assert not any(name in self.headers for name in ("Authorization", "Cookie", "Origin", "Forwarded"))
            assert self.headers["X-Integration-Signature"] == w.signature(
                secret, w.APP, "hsp", self.headers["X-Integration-Time"], nonce, self.path, raw
            )
            status = 410 if len(requests) == 2 else 200
            value = w.Fault("resource_withdrawn").data if status == 410 else {"allowed": True}
            body = w.jcs(value).encode()
            self.send_response(status)
            headers = w.headers("hsp", w.APP, self.path, body, nonce, status, w.sha(raw))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body if len(requests) < 3 else body + b" ")

    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        for k, v in dict(
            ALLOW_INTRANET_HTTP="1", HTTP_ORIGINS=origin, HSP_BASE_URL=origin, HSP_STUDYAGENT_KEY=w.encode(secret)
        ).items():
            monkeypatch.setenv("INTEGRATION_" + k, v)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:

            def check():
                return asyncio.run(w.call("hsp", "contexts/check", dict(CASES)["Check"], "Checked"))

            assert check() == {"allowed": True}
            for code in ("resource_withdrawn", "upstream_error"):
                with pytest.raises(w.Fault) as err:
                    check()
                assert err.value.code == code
            assert len(set(requests)) == 3
        finally:
            server.shutdown()
            thread.join(2)


def test_unknown_origin_and_rejected_preflight(lab):
    c, Session, _ = lab
    assert c.options(V1 + "/config", headers=BROWSER).status_code == 400
    assert c.get(V1 + "/config", headers={**BROWSER, "X-StudyAgent-Entry": "wrong"}).status_code == 403
    assert c.get(V1 + "/config", headers={**BROWSER, "X-StudyAgent-Entry": "direct"}).status_code == 403
    headers = {
        **BROWSER,
        "Authorization": "Bearer expired",
        "Cookie": service.EPOCH + "=" + EPOCH + "; " + service.FLOW + "=" + PROOF,
    }
    result = c.post("/api/auth/logout", headers=headers, json={"refresh_token": "expired"})
    assert result.status_code == 401 and len(result.headers.get_list("set-cookie")) == 2
    assert all("Max-Age=0" in k for k in result.headers.get_list("set-cookie"))


def test_guidance_preserves_open_questions_only():
    ctx = dict(public_json=w.jcs(CASES[21][1]["context"]), private_json=w.jcs(create()["context"]["private"]))
    text = "怎样选择研究对象？"
    assert socratic_service.integration_response(text, ctx, GuidanceStage.INITIAL, "怎么做", []) == text
    private = create()["context"]["private"]
    private["answer_md"] = ""
    ctx["private_json"] = w.jcs(private)
    assert socratic_service.integration_response(text, ctx, GuidanceStage.INITIAL, "怎么做", []) != text
