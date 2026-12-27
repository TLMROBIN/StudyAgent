"""Frozen interoperability fixtures and isolated application-level checks."""

import asyncio
import base64
import io
import json
import math
import os
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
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
from backend.routers import auth, campus_sso, chat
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
    student,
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


def test_delivery_migration_preserves_existing_pending_rows(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "prior.db"))
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TABLE integration_family_cleanup(
            family_id TEXT PRIMARY KEY NOT NULL, user_id INTEGER NOT NULL,
            access_jti TEXT NOT NULL, store_scope TEXT NOT NULL, due_ms BIGINT NOT NULL)""")
        conn.exec_driver_sql("INSERT INTO integration_family_cleanup VALUES('f',1,'j','memory:',7)")
    for _ in range(2):
        migrate(engine)
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT * FROM integration_family_cleanup").one() == (
                "f", 1, "j", "memory:", 7, "pending",
            )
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
    for r in (router.router, chat.router, auth.router, campus_sso.router):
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
EPOCH = "a" * 32 + w.sha('campus-epoch-tag-v1:auto:' + w.sha('["demo","campus","school1","ext1"]'))[:16]


def send(client, a):
    raw = w.jcs(a).encode()
    h = w.headers(a["source_app"], w.APP, w.HANDOFF, raw, w.opaque())
    request = client.build_request("POST", w.HANDOFF, headers=h, content=raw)
    request.headers.pop("cookie", None)
    return client.send(request)


def consume(client, a, created, *, proof=True, token=None):
    h = BROWSER.copy()
    if token:
        h["Authorization"] = "Bearer " + token
    if proof:
        h["Cookie"] = f"{service.EPOCH}={EPOCH}; {service.PREFIX}{a['nav_id']}={PROOF}"
    result = client.post(
        V1 + "/handoffs/" + created["handoff_id"] + "/consume",
        headers=h,
        json=dict(nav_id=a["nav_id"], consume_id=a["nav_id"], target_path=w.STUDENT, return_to=a["return_to"]),
    )
    if result.status_code == 200 and result.json()["session"]:
        client.cookies.set(service.EPOCH, EPOCH)
    return result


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
    assert claims["ceh"] == w.sha(EPOCH) and claims["auth_source"] == "campus_sso"
    refreshed = c.post("/api/auth/refresh", headers=BROWSER, json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    assert decode_token(refreshed.json()["access_token"])["integration_sub"] == "ext1"
    for kind in ("access_token", "refresh_token"):
        assert decode_token(refreshed.json()[kind])["handoff_delivery"] is True
        assert decode_token(refreshed.json()[kind])["ceh"] == w.sha(EPOCH)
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
        proxy.cookies.set(service.EPOCH, EPOCH)
        assert proxy.get(config, headers=gateway).status_code == 200
    with TestClient(c.app, client=("192.0.2.1", 8000), base_url=ORIGIN) as outside:
        for h in (headers, gateway):
            assert outside.get(config, headers=h).status_code == 403
    for method, path in (("PUT", V1 + "/preference"), ("POST", V1 + "/open")):
        for h in (gateway, {**gateway, "Sec-Fetch-Site": "same-origin"}):
            assert c.request(method, path, headers=h, json={}).json()["error"] == "origin_denied"
    with Session() as db:
        other = auth_service.issue_token_pair(db.get(User, 2), **login_claims("campus", "ext2"))
    other_epoch = "b" * 32 + w.sha('campus-epoch-tag-v1:auto:' + w.sha('["demo","campus","school1","ext2"]'))[:16]
    for path in (nav, context):
        assert c.get(path, headers={**gateway, "Authorization": "Bearer " + other["access_token"],
                                    "Cookie": f"{service.EPOCH}={other_epoch}"}).status_code == 404

    with Session() as db:
        auth_service.issue_token_pair(db.get(User, 1))
    for path in (config, nav, context):
        assert c.get(path, headers=gateway).status_code == 401


@pytest.mark.parametrize("method,op", [("GET", "config"), ("POST", "open"), ("PUT", "preference")])
def test_browser_origin_matrix(lab, monkeypatch, method, op):
    c, _, _ = lab
    token = exchange(lab)[2]["session"]["access_token"]
    app = [("X-Campus-Request", "1"), ("X-StudyAgent-Entry", "gateway"), ("Authorization", "Bearer " + token)]
    origin = ("Origin", ORIGIN)
    site = ("Sec-Fetch-Site", "same-origin")

    async def opened(*args):
        return {"ok": True}

    monkeypatch.setattr(service, "open_link", opened)
    payload = {"open": dict(CASES)["Open"], "preference": {"auto_expand": True}}.get(op)

    def check(headers, allowed=False):
        result = c.request(method, V1 + "/" + op, headers=headers, json=payload)
        if allowed:
            assert result.status_code == 200, result.text
        else:
            assert (result.status_code, result.json()["error"]) == (403, "origin_denied")

    check(app, method == "GET")
    check([*app, site], method == "GET")
    check([*app, origin], True)
    check([*app, origin, site], True)
    check([*app, ("Origin", "https://other.invalid")])
    check([*app, origin, origin])
    check([*app, origin, site, site])
    check([*app, origin, app[0]])
    check([*app[1:], origin])
    for value in ("cross-site", "same-site", "none", "", "same-origin, same-origin"):
        conflict = ("Sec-Fetch-Site", value)
        check([*app, conflict])
        check([*app, origin, conflict])
        check([*app, origin, site, conflict])
    if method == "GET":
        for host in ("other.invalid:18080", "127.0.0.1", "127.0.0.1:18081"):
            check([*app, ("Host", host)])
    else:
        direct = "http://127.0.0.1:18081"
        monkeypatch.setenv("INTEGRATION_DIRECT_ORIGIN", direct)
        check([app[0], app[2], ("X-StudyAgent-Entry", "direct"), ("Origin", direct)])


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


@pytest.mark.parametrize("legacy_record", [False, True])
def test_campus_confirmation_reuses_epoch_and_switch_revokes_old_families(
    lab, monkeypatch, delivery_store, tmp_path, legacy_record,
):
    c, Session, _ = lab
    backend, make_store = delivery_store
    family_store = make_store(backend)
    monkeypatch.setattr(auth_module, "store", family_store)
    monkeypatch.setattr(campus_sso, "store", make_store(backend))
    settings = get_settings()
    monkeypatch.setattr(settings, "web_base_path", "/")
    monkeypatch.setattr(settings, "campus_sso_allow_http", True)
    monkeypatch.setattr(campus_sso, "configured", lambda _: True)
    monkeypatch.setattr(campus_sso, "verify_campus_token", lambda number, _: campus_sso.CampusProfile(
        "school1", "ext" + number, number, "合成用户", UserRole.STUDENT,
    ))
    monkeypatch.setenv("INTEGRATION_IDENTITY_FILE", str(tmp_path / "not-present.json"))

    def confirm(number, refresh="", headers=None, entry="/api/auth/campus"):
        page = c.get(entry, params={"token": number})
        assert page.status_code == 200
        confirmation = re.search(r'name="confirmation" value="([^"]+)"', page.text)[1]
        verified = c.post(entry + "/confirm", headers=headers,
                          data={"confirmation": confirmation, "refresh_token": refresh})
        assert verified.status_code == 200
        access, renewal = (
            json.loads(re.search(rf'setItem\("studyagent-{kind}-token", ([^;]+)\);', verified.text)[1])
            for kind in ("access", "refresh")
        )
        return verified, decode_token(access), access, renewal

    c.cookies.set(service.EPOCH, w.opaque(), domain="127.0.0.1")
    _, first, first_access, refresh = confirm("1")
    original_refresh = decode_token(refresh)
    if legacy_record:
        family_store.set(auth_service._refresh_key(1, first["family_id"]), original_refresh["jti"])
    epoch = c.cookies[service.EPOCH]
    assert service.extract_campus_epoch_tag(epoch) == EPOCH[32:]
    assert first["ceh"] == w.sha(epoch) and first["auth_source"] == "campus_sso"
    proof = service.PREFIX + str(uuid4())
    c.cookies.set(proof, PROOF, domain="127.0.0.1")
    c.cookies.set(service.FLOW, PROOF, domain="127.0.0.1")
    response, second, _, _ = confirm("1", refresh, entry="/sso")
    assert second["ceh"] == first["ceh"] and c.cookies[service.EPOCH] == epoch
    assert second["family_id"] == first["family_id"]
    first_headers = {**BROWSER, "Authorization": "Bearer " + first_access}
    assert c.get("/api/auth/me", headers=first_headers).status_code == 200
    cookies = response.headers.get_list("set-cookie")
    for deleted in (proof, service.FLOW, "studyagent_oidc_state", "studyagent_oidc_verifier"):
        assert any(value.startswith(deleted + "=") and "Max-Age=0" in value for value in cookies)

    _, third, _, no_hint_refresh = confirm("1", entry="/sso")
    assert third["family_id"] == first["family_id"]
    assert decode_token(no_hint_refresh)["jti"] == original_refresh["jti"]
    assert c.get("/api/auth/me", headers=first_headers).status_code == 200
    monkeypatch.delenv("INTEGRATION_IDENTITY_FILE")
    refreshed = c.post("/api/auth/refresh", headers=BROWSER, json={"refresh_token": refresh})
    assert refreshed.status_code == 200
    assert decode_token(refreshed.json()["refresh_token"])["family_id"] == first["family_id"]

    c.cookies.set(service.EPOCH, "f" * 32 + epoch[32:], domain="127.0.0.1")
    _, changed, changed_access, refresh = confirm("1", refreshed.json()["refresh_token"])
    assert changed["ceh"] != first["ceh"] and changed["family_id"] != first["family_id"]
    assert c.get("/api/auth/me", headers={"Authorization": "Bearer " + first_access}).status_code == 401
    with Session() as db:
        extra = auth_service.issue_token_pair(db.get(User, 2))
    response, switched, _, _ = confirm("2", refresh, {"X-Refresh-Token": extra["refresh_token"]})
    assert response.status_code == 200 and c.cookies[service.EPOCH] != epoch
    assert switched["ceh"] == w.sha(c.cookies[service.EPOCH])
    assert not auth_service.is_current_family(1, changed["family_id"])
    assert c.get("/api/auth/me", headers={"Authorization": "Bearer " + changed_access}).status_code == 401
    assert not auth_service.is_current_family(2, decode_token(extra["refresh_token"])["family_id"])
    assert c.post("/api/auth/logout").status_code == 200
    _, relogin, _, _ = confirm("2")
    assert relogin["ceh"] != switched["ceh"]


def test_confirm_preserves_a_delivered_family(lab, monkeypatch, delivery_store):
    client, Session, _ = lab
    backend, make_store = delivery_store
    monkeypatch.setattr(auth_module, "store", make_store(backend))
    old_pair = exchange(lab)[2]["session"]
    old_claims = decode_token(old_pair["access_token"])
    with Session() as db:
        pair = auth_service.issue_token_pair(
            db.get(User, 1), **login_claims("campus", "ext1", campus_epoch=EPOCH), reuse_campus_db=db,
        )
    for token in pair["access_token"], pair["refresh_token"]:
        claims = decode_token(token)
        assert claims["handoff_delivery"] is True and claims["family_id"] == old_claims["family_id"]
    assert client.get("/api/auth/me", headers={**BROWSER, "Authorization": "Bearer " + old_pair["access_token"]}).status_code == 200


@pytest.mark.parametrize("route", ["/api/auth/me", "/api/auth/refresh", V1 + "/config", "/api/chat/history"])
def test_gateway_epoch_mismatch_revokes_family(lab, monkeypatch, delivery_store, route):
    c, Session, _ = lab
    backend, make_store = delivery_store
    monkeypatch.setattr(auth_module, "store", make_store(backend))
    with Session() as db:
        tokens = auth_service.issue_token_pair(db.get(User, 1), **login_claims("campus", "ext1", campus_epoch=EPOCH))
    headers = {"Authorization": "Bearer " + tokens["access_token"]}
    assert c.get("/api/auth/me", headers=headers).status_code == 200
    headers.update(BROWSER)
    c.cookies.set(service.EPOCH, "f" * 32 + EPOCH[32:])
    if route.endswith("/refresh"):
        denied = c.post(route, headers=headers, json={"refresh_token": tokens["refresh_token"]})
    else:
        denied = c.get(route, headers=headers)
    assert denied.status_code == 401
    assert denied.json()["detail"]["error"] == "campus_session_invalidated"
    assert not auth_service.is_current_family(1, decode_token(tokens["access_token"])["family_id"])


def test_missing_epoch_and_legacy_principal_change(lab):
    c, Session, _ = lab
    with Session() as db:
        user = db.get(User, 1)
        current = auth_service.issue_token_pair(user, **login_claims("campus", "ext1", campus_epoch=EPOCH))
        denied = c.get("/api/auth/me", headers={**BROWSER, "Authorization": "Bearer " + current["access_token"]})
        assert denied.json()["detail"]["error"] == "campus_session_invalidated"
        legacy = auth_service.issue_token_pair(user, **login_claims("campus", "ext1"))
    headers = {**BROWSER, "Authorization": "Bearer " + legacy["access_token"]}
    assert c.get("/api/auth/me", headers=headers).status_code == 200
    config = c.get(V1 + "/config", headers=headers)
    assert config.json()["enabled"] and "set-cookie" not in config.headers
    c.cookies.set(service.EPOCH, EPOCH)
    assert c.get("/api/auth/me", headers=headers).status_code == 200
    c.cookies.set(service.EPOCH, "0" * 48)
    assert c.get("/api/auth/me", headers=headers).json()["detail"]["error"] == "campus_session_invalidated"


@pytest.mark.parametrize("body", [None, {"refresh_token": ""}, {"refresh_token": "invalid"}, {"refresh_token": []}])
def test_logout_clears_all_visible_grants_without_valid_tokens(lab, body):
    c, _, _ = lab
    proof = service.PREFIX + str(uuid4())
    cookies = {service.EPOCH: EPOCH, service.FLOW: PROOF, proof: PROOF}
    response = c.post("/api/auth/logout", json=body, headers={
        "Cookie": "; ".join(f"{key}={value}" for key, value in cookies.items()),
    })
    expired = response.headers.get_list("set-cookie")
    assert {value.split("=", 1)[0] for value in expired if "Max-Age=0" in value} == cookies.keys()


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

        def stage_delivery_member(self, members, family, due_ms):
            staged = super().stage_delivery_member(members, family, due_ms)
            self.checkpoint("members")
            return staged

        def publish_family(self, *args):
            self.checkpoint("publish")
            published = super().publish_family(*args)
            self.checkpoint("lost_ack")
            return published

        def revoke_delivery(self, *args):
            if self.failing:
                raise OSError("cleanup unavailable")
            super().revoke_delivery(*args)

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
    denied = c.get(V1 + "/config", headers=dict(
        BROWSER, Authorization="Bearer " + signed["access"], Cookie=f"{service.EPOCH}={EPOCH}",
    ))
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
        assert one(db, "SELECT state FROM integration_family_cleanup")["state"] == "revoked"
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
        assert one(db, "SELECT state FROM integration_family_cleanup")["state"] == "revoked"
        execute(
            db, "INSERT INTO integration_family_cleanup VALUES('abandoned',1,'unused',:scope,:d,'pending')",
            scope=auth_service.family_store_scope(), d=w.now() + 120000,
        )
    store.set(auth_service._refresh_key(1, "abandoned"), "old")
    asyncio.run(receipts.deliver())
    assert store.get(auth_service._refresh_key(1, "abandoned")) == "old"
    monkeypatch.setattr(service, "now", lambda: w.now() + 121000)
    asyncio.run(receipts.deliver())
    assert store.get(auth_service._refresh_key(1, "abandoned")) is None
    assert auth_service.is_current_family(1, winner)


@pytest.mark.parametrize("outage", ["none", "db", "both"])
def test_sweep_before_first_write_fences_late_publisher(lab, monkeypatch, delivery_store, outage):
    c, Session, _ = lab
    backend, make_store = delivery_store
    store = make_store(backend)
    monkeypatch.setattr(auth_module, "store", store)
    ticket = create()
    created = send(c, ticket).json()
    reserved = {}
    original_set = store.set
    original_publish = store.publish_family
    published = []

    def record(*args):
        result = original_publish(*args)
        published.append(result)
        return result

    def pause(key, value, ttl_seconds=None):
        if not reserved:
            with Session() as other:
                row = one(other, "SELECT * FROM integration_family_cleanup")
                reserved.update(row)
                assert row["state"] == "pending" and key == auth_service._refresh_key(1, row["family_id"])
                monkeypatch.setattr(service, "now", lambda: w.now() + 121000)
                service.retry_family_cleanup(other)
                assert one(other, "SELECT state FROM integration_family_cleanup")["state"] == "revoked"
                assert store.get(store.delivery_tombstone(row["family_id"])) == "1"
            # Even if the late publisher can no longer reach SQLite or perform
            # compensation, the sweep already fenced its family in the store.
            if outage != "none":
                def unavailable(*args, **kwargs):
                    raise OSError("offline")

                patch.setattr(service, "immediate", unavailable)
                if outage == "both":
                    patch.setattr(store, "revoke_delivery", unavailable)
        original_set(key, value, ttl_seconds)

    with monkeypatch.context() as patch:
        patch.setattr(store, "set", pause)
        patch.setattr(store, "publish_family", record)
        assert consume(c, ticket, created).status_code == 401
    family = reserved["family_id"]
    asyncio.run(receipts.deliver())
    assert not any(published)
    assert not auth_service.is_current_family(1, family)
    members = auth_service._user_families_key(1)
    assert family not in store.smembers(members)
    with Session() as db:
        assert not auth_service.is_active_session(db, 1, {"family_id": family, "handoff_delivery": True})
        assert one(db, "SELECT state FROM integration_family_cleanup")["state"] == "revoked"
        assert one(db, "SELECT proof_hash,epoch_hash,payload_json FROM integration_handoff") == {
            "proof_hash": None, "epoch_hash": None, "payload_json": None,
        }
    if outage == "both":
        # Age the failed delivery past retention, including its expiring
        # store keys. No pending row or tombstone can repair the set now.
        elapsed = auth_service.refresh_ttl + 300
        monkeypatch.setattr(receipts, "now", lambda: w.now() + elapsed * 1000)
        for key in (store.delivery_tombstone(family), auth_service._refresh_key(1, family),
                    auth_service._access_subject_key(reserved["access_jti"])):
            if store.is_distributed:
                store.client.expireat(store._key(key), 1)
            elif key in store._values:
                store._values[key].expires_at -= timedelta(seconds=elapsed)
            assert store.get(key) is None
        asyncio.run(receipts.deliver())
        with Session() as db:
            assert one(db, "SELECT state FROM integration_family_cleanup") is None
            assert not store.smembers(members)
            newer = auth_service.issue_token_pair(db.get(User, 1))
            winner = decode_token(newer["access_token"])["family_id"]
            assert store.smembers(members) == {winner}
            assert auth_service.is_current_family(1, winner)


@pytest.mark.parametrize("store_down", [False, True])
def test_db_unavailable_after_publish_never_authorizes_pending_tokens(lab, monkeypatch, delivery_store, store_down):
    c, Session, _ = lab
    backend, make_store = delivery_store
    store = make_store(backend)
    monkeypatch.setattr(auth_module, "store", store)
    ticket = create()
    created = send(c, ticket).json()
    original_publish = store.publish_family
    published = []
    attempts = []
    original_revoke = store.revoke_delivery

    def unavailable(*args, **kwargs):
        raise OSError("no SQLite writer")

    def revoke(*args):
        attempts.append(args)
        if store_down:
            raise OSError("store also unavailable")
        original_revoke(*args)

    def publish(*args):
        assert original_publish(*args)
        with Session() as other:
            row = one(other, "SELECT * FROM integration_family_cleanup")
            family = row["family_id"]
            assert auth_service.is_current_family(1, family)
            assert not auth_service.is_active_session(other, 1, {"family_id": family, "handoff_delivery": True})
            published.append(row)
        patch.setattr(service, "immediate", unavailable)
        return True

    with monkeypatch.context() as patch:
        patch.setattr(store, "publish_family", publish)
        patch.setattr(store, "revoke_delivery", revoke)
        assert consume(c, ticket, created).status_code == 401
    assert len(attempts) == len(published) == 1
    family = published[0]["family_id"]
    assert auth_service.is_current_family(1, family) == store_down
    assert bool(store.get(store.delivery_tombstone(family))) != store_down
    with Session() as db:
        assert not auth_service.is_active_session(db, 1, {"family_id": family, "handoff_delivery": True})
        assert one(db, "SELECT state FROM integration_family_cleanup")["state"] == "pending"
        newer = auth_service.issue_token_pair(db.get(User, 1))
    monkeypatch.setattr(service, "now", lambda: w.now() + 121000)
    asyncio.run(receipts.deliver())
    with Session() as db:
        assert one(db, "SELECT state FROM integration_family_cleanup")["state"] == "revoked"
        assert auth_service.is_active_session(db, 1, decode_token(newer["access_token"]))
        assert not auth_service.is_active_session(db, 1, {"family_id": family, "handoff_delivery": True})
    assert store.get(store.delivery_tombstone(family)) == "1"
    assert consume(c, ticket, created).status_code == 401


def test_delivery_store_checks_deadline_and_tombstone_inside_cas(delivery_store):
    backend, make_store = delivery_store
    store = make_store(backend)
    family = str(uuid4())
    current, members, refresh, access = "current", "members", "refresh", "access"
    args = (current, members, refresh, access, "old-refresh", None, family, 60)

    def stage():
        store.set(refresh, "jti")
        store.set(access, "user")
        store.sadd(members, family)

    assert not store.stage_delivery_member(members, family, w.now() - 1000)
    assert not store.smembers(members)
    stage()
    assert not store.publish_family(*args, w.now() - 1000)
    assert store.get(current) is None
    assert not store.smembers(members)
    store.revoke_delivery(current, members, refresh, access, family, auth_service.refresh_ttl)
    assert store.get(refresh) is store.get(access) is None
    assert not store.smembers(members)
    marker = store.delivery_tombstone(family)
    if store.is_distributed:
        remaining = store.client.ttl(store._key(marker))
    else:
        expiry = store._values[marker].expires_at
        remaining = expiry.timestamp() - w.now() / 1000
    assert remaining >= auth_service.refresh_ttl - 2
    store.sadd(members, "winner")
    assert not store.stage_delivery_member(members, family, w.now() + 120000)
    assert store.smembers(members) == {"winner"}
    stage()
    assert not store.publish_family(*args, w.now() + 120000)
    assert store.get(current) is None
    assert store.smembers(members) == {"winner"}


@pytest.mark.parametrize("failure", ["missing", "revoked", "tombstone"])
def test_delivery_access_and_refresh_need_positive_confirmation(lab, monkeypatch, delivery_store, failure):
    c, Session, _ = lab
    backend, make_store = delivery_store
    store = make_store(backend)
    monkeypatch.setattr(auth_module, "store", store)
    tokens = exchange(lab)[2]["session"]
    claims = decode_token(tokens["access_token"])
    with Session.begin() as db:
        assert auth_service.is_active_session(db, 1, claims)
        if failure == "missing":
            execute(db, "DELETE FROM integration_family_cleanup")
        elif failure == "revoked":
            execute(db, "UPDATE integration_family_cleanup SET state='revoked'")
        else:
            store.set(store.delivery_tombstone(claims["family_id"]), "1")
    assert auth_service.is_current_family(1, claims["family_id"])
    assert c.get("/api/auth/me", headers={"Authorization": "Bearer " + tokens["access_token"]}).status_code == 401
    assert c.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401


@pytest.mark.parametrize("age,status", [(119999, 200), (120000, 401), (299999, 401), (300000, 410)])
def test_proof_boundaries(lab, monkeypatch, age, status):
    c, _, _ = lab
    a = create()
    created = send(c, a).json()
    monkeypatch.setattr(service, "now", lambda: a["issued_ms"] + age)
    assert consume(c, a, created).status_code == status


@pytest.mark.parametrize("channel,sub", [("oidc", "s1"), ("campus", "ext1"), ("password", None)])
def test_legacy_password_flag_requires_federated_session(lab, monkeypatch, channel, sub):
    client, Session, checks = lab
    monkeypatch.setenv("INTEGRATION_CAMPUS_BRIDGE_ENABLED", "0")
    with Session.begin() as db:
        user = db.get(User, 1)
        user.must_change_password = True
        claims = login_claims(channel, sub) if sub else {}
        token = auth_service.issue_token_pair(user, **claims)["access_token"]

    headers = dict(BROWSER, Authorization="Bearer " + token)
    assert client.get(V1 + "/config", headers=headers).json()["enabled"] is bool(sub)
    ticket = create(campus=False)
    ticket["identity"] = identity(channel, sub) if sub else identity("oidc", "s1")
    created = send(client, ticket)
    assert created.status_code == 200, created.text
    result = consume(client, ticket, created.json(), proof=False, token=token)
    if sub:
        assert result.status_code == 200, result.text
        assert result.json()["session"] is None
    else:
        assert result.status_code == 403 and result.json()["error"] == "identity_unbound" and not checks
        with Session() as db, pytest.raises(w.Fault, match="forbidden"):
            student(db, 1)


@pytest.fixture
def oidc_login(lab, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    import httpx
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwk, jwt

    client, Session, _ = lab
    monkeypatch.setenv("INTEGRATION_CAMPUS_BRIDGE_ENABLED", "0")
    monkeypatch.delenv("INTEGRATION_IDENTITY_FILE")
    with Session.begin() as db:
        execute(db, "DELETE FROM integration_oidc_binding")
        db.get(User, 1).must_change_password = True

    # Mock only the provider's HTTP endpoints. The callback verifies the signed ID token.
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwk.construct(key.public_key(), "RS256").to_dict()
    settings = get_settings()
    provider = auth.oidc_service
    http_client = httpx.Client

    def login(resume=None, **overrides):
        query = {"resume": resume} if resume else {}
        response = client.get("/api/auth/oidc/login", params=query, follow_redirects=False)
        params = parse_qs(urlsplit(response.headers["location"]).query)
        claims = dict(
            iss=settings.oidc_issuer,
            sub="s1",
            preferred_username="user1",
            aud=settings.oidc_client_id,
            exp=w.now() // 1000 + 300,
            nonce=params["nonce"][0],
        )
        claims.update(overrides)

        def respond(request):
            if str(request.url) == provider.token_endpoint:
                return httpx.Response(200, json={"id_token": jwt.encode(claims, key, algorithm="RS256")})
            assert str(request.url) == provider.jwks_uri
            return httpx.Response(200, json={"keys": [public]})

        monkeypatch.setattr(httpx, "Client", lambda **kw: http_client(transport=httpx.MockTransport(respond), **kw))
        return client.get("/api/auth/oidc/callback", params={"state": params["state"][0], "code": "synthetic"})

    return login


def oidc_access(response):
    assert response.status_code == 200
    return response.text.split('localStorage.setItem("studyagent-access-token", ', 1)[1].split("'")[1]


def test_ordinary_oidc_login_registers_once_and_consumes_handoff(lab, oidc_login):
    client, Session, _ = lab
    for _ in range(2):
        client.cookies.set(service.EPOCH, EPOCH, domain="127.0.0.1")
        response = oidc_login()
        token = oidc_access(response)
        assert any(value.startswith(service.EPOCH + "=") and "Max-Age=0" in value
                   for value in response.headers.get_list("set-cookie"))
        assert service.EPOCH not in client.cookies
        with Session() as db:
            assert execute(db, "SELECT * FROM integration_oidc_binding").all() == [
                ("demo", get_settings().oidc_issuer, "s1", 1)
            ]
        headers = dict(BROWSER, Authorization="Bearer " + token)
        assert client.get("/api/auth/me", headers=headers).json()["must_change_password"] is True
        assert client.get(V1 + "/config", headers=headers).json()["enabled"] is True
        ticket = create(campus=False)
        ticket["identity"] = identity("oidc", "s1")
        created = send(client, ticket)
        assert created.status_code == 200
        assert consume(client, ticket, created.json(), proof=False, token=token).status_code == 200


@pytest.mark.parametrize("conflict", ["subject", "user", "issuer", "issuer_with_file", "school"])
def test_ordinary_oidc_login_never_replaces_conflicting_binding(lab, oidc_login, conflict, tmp_path, monkeypatch):
    client, Session, _ = lab
    school = "other" if conflict == "school" else "demo"
    issuer = "https://old.example.test" if conflict.startswith("issuer") else get_settings().oidc_issuer
    sub = "other" if conflict == "user" else "s1"
    uid = 2 if conflict == "subject" else 1
    with Session.begin() as db:
        execute(db, "INSERT INTO integration_oidc_binding VALUES(:school,:i,:s,:u)", school=school, i=issuer, s=sub, u=uid)
    if conflict == "issuer_with_file":
        path = tmp_path / "identities.json"
        path.write_text(w.jcs(dict(CASES)["IdentityFile"]))
        path.chmod(0o600)
        monkeypatch.setenv("INTEGRATION_IDENTITY_FILE", str(path))
    headers = dict(BROWSER, Authorization="Bearer " + oidc_access(oidc_login()))
    assert client.get("/api/auth/me", headers=headers).json()["id"] == 1
    assert client.get(V1 + "/config", headers=headers).json()["enabled"] is False
    denied = client.put(V1 + "/preference", headers=headers, json={"auto_expand": True})
    assert denied.status_code == 403 and denied.json()["error"] == "identity_unbound"
    with Session() as db:
        assert execute(db, "SELECT * FROM integration_oidc_binding").all() == [(school, issuer, sub, uid)]


def test_ordinary_oidc_login_before_migration(lab, oidc_login):
    client, Session, _ = lab
    with Session.begin() as db:
        execute(db, "DROP TABLE integration_oidc_binding")
    headers = dict(BROWSER, Authorization="Bearer " + oidc_access(oidc_login()))
    assert client.get("/api/auth/me", headers=headers).json()["id"] == 1


def test_oidc_resume_rejects_subject_bound_to_another_local_account(lab, oidc_login):
    client, Session, _ = lab
    with Session.begin() as db:
        execute(db, "INSERT INTO integration_oidc_binding VALUES('demo',:i,'s1',2)", i=get_settings().oidc_issuer)
    ticket = create(campus=False)
    ticket["identity"] = identity("oidc", "s1")
    needed = consume(client, ticket, send(client, ticket).json(), proof=False)
    client.cookies.set(service.FLOW, client.cookies.get(service.FLOW), path="/")
    response = oidc_login(resume=needed.json()["resume"])
    assert response.status_code == 403 and response.json()["error"] == "identity_unbound"


def test_ordinary_oidc_login_survives_busy_database(lab, oidc_login):
    client, Session, _ = lab
    with Session() as locked:
        execute(locked, "BEGIN IMMEDIATE")
        token = oidc_access(oidc_login())
        assert not execute(locked, "SELECT * FROM integration_oidc_binding").all()
    headers = dict(BROWSER, Authorization="Bearer " + token)
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert client.get(V1 + "/config", headers=headers).json()["enabled"] is False


def test_competing_oidc_logins_keep_one_owner(lab):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, Session, _ = lab
    with Session.begin() as db:
        execute(db, "DELETE FROM integration_oidc_binding")
    ready = Barrier(2)

    def login(uid):
        claims = dict(iss=get_settings().oidc_issuer, sub="shared", preferred_username=f"user{uid}")
        with Session() as db:
            ready.wait(timeout=5)
            return auth.oidc_service.issue_local_tokens_for_claims(db, claims)["access_token"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(login, (1, 2)))
    with Session() as db:
        owner = execute(db, "SELECT local_user_id FROM integration_oidc_binding").scalar_one()
    for uid, token in enumerate(tokens, 1):
        headers = dict(BROWSER, Authorization="Bearer " + token)
        assert client.get(V1 + "/config", headers=headers).json()["enabled"] is (uid == owner)


@pytest.mark.parametrize("account", ["teacher", "inactive", "graduated"])
def test_oidc_login_only_binds_active_students(lab, oidc_login, account):
    _, Session, _ = lab
    with Session.begin() as db:
        user = db.get(User, 1)
        if account == "teacher":
            user.role = UserRole.TEACHER
        elif account == "inactive":
            user.is_active = False
        else:
            user.graduated_at = datetime.now(UTC)
    assert oidc_login().status_code == (200 if account == "teacher" else 401)
    with Session() as db:
        assert not execute(db, "SELECT * FROM integration_oidc_binding").all()


@pytest.mark.parametrize("claims", [{"iss": "https://wrong.test"}, {"sub": ""}, {"nonce": "wrong"}])
def test_rejected_oidc_callback_does_not_register(lab, oidc_login, claims):
    _, Session, _ = lab
    assert oidc_login(**claims).status_code == 401
    with Session() as db:
        assert not execute(db, "SELECT * FROM integration_oidc_binding").all()


def test_oidc_claims_without_issuer_do_not_bind(lab):
    client, Session, _ = lab
    with Session.begin() as db:
        db.get(User, 1).must_change_password = True
        execute(db, "DELETE FROM integration_oidc_binding")
        tokens = auth.oidc_service.issue_local_tokens_for_claims(db, {"preferred_username": "user1", "sub": "s1"})
    headers = dict(BROWSER, Authorization="Bearer " + tokens["access_token"])
    assert client.get("/api/auth/me", headers=headers).json()["must_change_password"] is True
    assert client.get(V1 + "/config", headers=headers).json()["enabled"] is False
    ticket = create(campus=False)
    ticket["identity"] = identity("oidc", "s1")
    assert send(client, ticket).json()["error"] == "identity_unbound"


@pytest.mark.parametrize("channel,sub", [("oidc", "s1"), ("campus", "ext1")])
@pytest.mark.parametrize("inactive", [True, False])
def test_federated_handoff_rechecks_account_and_chat_permission(lab, channel, sub, inactive):
    client, Session, checks = lab
    with Session.begin() as db:
        user = db.get(User, 1)
        user.must_change_password = True
        token = auth_service.issue_token_pair(user, **login_claims(channel, sub))["access_token"]
    ticket = create(campus=False)
    ticket["identity"] = identity(channel, sub)
    created = send(client, ticket)
    assert created.status_code == 200, created.text
    with Session.begin() as db:
        user = db.get(User, 1)
        if inactive:
            user.is_active = False
        else:
            user.chat_banned_until = datetime.now(UTC) + timedelta(hours=1)
    denied = consume(client, ticket, created.json(), proof=False, token=token)
    assert denied.status_code == 403 and not checks
    assert denied.json()["error"] == ("identity_unbound" if inactive else "forbidden")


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


def test_reused_chat_returns_to_its_consumed_parent_not_latest_context(lab, monkeypatch):
    client, Session, _ = lab
    with Session.begin() as db:
        db.add(Conversation(id=6, subject="物理", student_id=1))
    w1 = create()
    w1["source"].update(kind="wrong", wrong_id="w1")
    w1["return_to"] = "/physics/app?practice=w1"
    landing = consume(client, w1, send(client, w1).json()).json()
    assert landing["path"] == w.STUDENT + "?c=7"
    token = landing["session"]["access_token"]
    headers = dict(BROWSER, Authorization="Bearer " + token)
    with Session.begin() as db:
        for role, message in [(MessageRole.USER, "如何分析加速度？"), (MessageRole.ASSISTANT, "先选哪个物体？")]:
            db.add(Message(role=role, content=message, turn_index=1, conversation_id=7))

    target = CASES[2][1]["target"]
    remote_check = w.call

    async def remote(peer, op, body, result):
        if op == "contexts/check":
            return await remote_check(peer, op, body, result)
        return dict(handoff_id=PROOF, expires_at=json.loads(body)["issued_ms"] + 300000)

    async def recommend(*args):
        return dict(questions=dict(CASES)["Cards"]["questions"], animations=[target])

    monkeypatch.setattr(w, "call", remote)
    monkeypatch.setattr(search, "recommend", recommend)

    def visit(parent, destination=target):
        return client.post(V1 + "/open", headers=headers, json=dict(
            request_id=str(uuid4()), source=dict(kind="chat", conversation_id=7, message_id=2),
            return_to=w.STUDENT + "?c=7#msg-2", target=destination, parent_id=parent,
        ))

    n1 = w1["nav_id"]
    n2 = visit(n1, CASES[1][1]["target"]).json()["nav_id"]
    t2 = create()
    t2["source"].update(kind="trial", trial_id="t2")
    t2["return_to"] = "/physics/app?trial=t2"
    assert consume(client, t2, send(client, t2).json(), token=token).json()["path"] == landing["path"]
    ctx = client.get(V1 + "/conversations/7/context", headers=headers)
    assert ctx.headers["etag"] == '"' + t2["nav_id"] + '"'
    for parent in (n1, None):
        result = visit(parent)
        assert result.status_code == 200, result.text
        back = client.get(V1 + "/navigation/" + result.json()["nav_id"], headers=headers)
        assert back.json()["return_to"] == landing["path"] + "#msg-2"
        if parent:
            assert back.headers["Link"] == "<" + V1 + "/navigation/" + n1 + '>; rel="up"'
            assert client.get(V1 + "/navigation/" + n1, headers=headers).json()["return_to"] == w1["return_to"]
        else:
            assert "Link" not in back.headers
    assert visit(n2).status_code == 404  # Outbound, not consumed.
    unconsumed = create()
    assert send(client, unconsumed).status_code == 200
    assert visit(unconsumed["nav_id"]).status_code == 404
    with Session.begin() as db:
        execute(db, "UPDATE integration_handoff SET user_key='other' WHERE nav_id=:n", n=n1)
    assert visit(n1).status_code == 404
    with Session.begin() as db:
        execute(db, "UPDATE integration_handoff SET user_key=:u,nav_expires_ms=0 WHERE nav_id=:n",
                u=service.user_key(1), n=n1)
    assert visit(n1).json()["error"] == "flow_expired"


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
    assert denied.json()["error"] == "sso_expired" and denied.json()["resume"] is None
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
