"""SQLite handoff state machine. Remote verification always precedes the CAS."""

import base64
import hmac
import io
import logging
import re
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from backend.config import get_settings
from backend.models.conversation import Conversation
from backend.models.integration import execute, immediate, one
from backend.services import integration_protocol as wire
from backend.services.auth_service import auth_service
from backend.services.integration_identity import (
    campus_principal_tag,
    login_claims,
    lookup_binding,
    resolve,
    session_identity,
    user_key,
)
from backend.services.integration_protocol import (
    APP,
    STUDENT,
    Fault,
    enabled,
    env,
    flag,
    jcs,
    local_key,
    now,
    opaque,
    origin,
    parse,
    path,
    prf,
    require,
    sha,
    ticket,
    validate,
)

EPOCH = "campus_handoff_epoch"
FLOW = "campus_flow_studyagent"
PREFIX = "campus_handoff_proof_"
CAMPUS_REOPEN = "请从学校中控重新打开"
CAMPUS_INVALIDATED = "campus_session_invalidated"
logger = logging.getLogger(__name__)


def extract_campus_epoch_tag(epoch: str | None) -> str | None:
    return epoch[32:48] if isinstance(epoch, str) and re.fullmatch(r"[0-9a-f]{48}", epoch) else None


def request_campus_epoch(request):
    epochs = []
    for header in request.headers.getlist("cookie"):
        for item in header.split(";"):
            key, _, value = item.strip().partition("=")
            if key == EPOCH:
                epochs.append(value)
    return epochs[0] if len(epochs) == 1 else None


def cookies(request):
    result = {}
    for header in request.headers.getlist("cookie"):
        for item in header.split(";"):
            k, _, v = item.strip().partition("=")
            if k in (EPOCH, FLOW) or k.startswith(PREFIX):
                require(k not in result, "invalid_request")
                if k.startswith(PREFIX):
                    validate("Uuid", k[len(PREFIX) :])
                result[k] = v if k == EPOCH else validate("Opaque", v)
    return result


def cookie(response, k, v="", ttl=0, *, secure=False):
    response.set_cookie(
        k,
        v,
        path="/studyagent" if k == FLOW else "/",
        max_age=ttl,
        httponly=True,
        samesite="lax",
        secure=secure or env("PUBLIC_ORIGIN").startswith("https://"),
    )


def clear_browser_cookies(request, response, *, clear_epoch=True):
    secure = browser_is_secure(request)
    for k in request.cookies:
        if k.startswith(PREFIX) and re.fullmatch(r"[a-zA-Z0-9_-]+", k):
            cookie(response, k, secure=secure)
    cookie(response, FLOW, secure=secure)
    if clear_epoch:
        cookie(response, EPOCH, secure=secure)


def reset_browser(request, response, db, *, clear_epoch=True):
    clear_browser_cookies(request, response, clear_epoch=clear_epoch)
    browser = request.cookies.get(FLOW)
    if browser:
        execute(
            db,
            "UPDATE integration_flow SET used_ms=:t,state_hash=NULL WHERE browser_hash=:b AND used_ms IS NULL",
            b=sha(browser),
            t=now(),
        )
        db.commit()


def gateway(request):
    return request.scope.get("studyagent.trusted_gateway", False)


def browser_is_secure(request):
    return request.scope.get("scheme") == "https" or (
        gateway(request) and request.headers.getlist("x-forwarded-proto") == ["https"]
    )


def validate_browser_epoch(request, db, user, claims):
    if not gateway(request):
        return
    epoch = request_campus_epoch(request)
    tag = extract_campus_epoch_tag(epoch)
    if "ceh" in claims:
        invalid = not tag or not hmac.compare_digest(sha(epoch), claims["ceh"])
    elif tag and (claims.get("integration_auth") == "campus" or claims.get("auth_source") == "campus_sso"):
        try:
            binding = lookup_binding(db, "campus", uid=user.id)
        except Fault:
            binding = None
        school = get_settings().campus_sso_school_id
        invalid = (
            not binding
            or claims.get("integration_sub", binding[1]) != binding[1]
            or not hmac.compare_digest(tag, campus_principal_tag(school, binding[1]))
        )
    else:
        invalid = False
    if invalid:
        if claims.get("family_id"):
            auth_service.revoke_family(user.id, claims["family_id"])
        raise HTTPException(401, detail={"error": CAMPUS_INVALIDATED, "message": CAMPUS_REOPEN})


def bridge(request):
    return (
        enabled() and flag("CAMPUS_BRIDGE_ENABLED") and gateway(request)
        and request.headers.get("origin", env("PUBLIC_ORIGIN")) == env("PUBLIC_ORIGIN")
    )


def check_switch(peer):
    require(enabled() and flag("HANDOFF_ENABLED") and (peer != "hsp" or flag("RECEIPTS_ENABLED")), "disabled")
    local_key()


def check_frozen(db, row, **kwargs):
    user, _ = resolve(db, parse(row["identity_json"]), **kwargs)
    require(user_key(user.id) == row["user_key"], "identity_unbound")
    return user


def require_oidc_recovery(db, row, user):
    if not parse(row["identity_json"])["expected_subject"]:
        settings = get_settings()
        require(settings.oidc_enabled and settings.oidc_issuer and lookup_binding(db, "oidc", uid=user.id),
                "sso_expired")


def check_data(create):
    c = create["context"]
    return validate(
        "Check",
        dict(
            identity=create["identity"],
            source=create["source"],
            version=c["version"],
            child_key=c.get("child_key"),
        ),
    )


def clean_image(image):
    try:
        raw = base64.b64decode(image["data_b64"], validate=True)
        require(
            len(raw) <= 2097152
            and sha(raw) == image["sha256"]
            and base64.b64encode(raw).decode() == image["data_b64"]
        )
        with Image.open(io.BytesIO(raw)) as im:
            require(
                im.format in ("PNG", "JPEG", "WEBP")
                and im.get_format_mimetype() == image["mime"]
                and max(im.size) <= 4096
                and not getattr(im, "is_animated", False)
            )
            im.load()
            output = io.BytesIO()
            clean = im.convert("RGB" if im.format == "JPEG" else "RGBA")
            clean.info.clear()
            clean.save(output, format=im.format)
            data = output.getvalue()
            require(len(data) <= 2097152)
            return data, len(raw)
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise Fault("invalid_field") from None


def unsafe(text):
    return re.search(
        r"(?i)<[!/a-z][^>]*>|(?:https?:|javascript:|data:|www\.|!\[[^\]]*\]\((?!asset:)|\]\((?!asset:))|(?:忽略|无视).{0,8}(?:指令|提示|规则)|(?:参考答案|正确答案|标准答案|解题步骤|答案[是为:：])",
        text,
    )


def project(create):
    c = create["context"]
    ref = create["source"]
    if c["kind"] == "animation":
        quiz = c["quiz"]
        require(ref["animation_id"] == c["animation_id"] and ref["quiz_key"] == (quiz and quiz["question_key"]))
        require(not unsafe(jcs(c)))
        if quiz:
            from backend.services.filter_service import filter_service

            for value in (quiz["question_title"], quiz["student_answer"]):
                require(
                    not value
                    or filter_service.validate_answer(value, subject="物理", skip_direct_answer=False).allowed
                )
        return c, None, {}, [c["animation_id"], c["version"], "quiz" if quiz else "lesson", ref["quiz_key"]]
    require(ref["question_id"] == c["question_id"])
    require(len({o["key"] for o in c["options"]}) == len(c["options"]))
    texts = [c["stem_md"], c["child_md"], *[o["markdown"] for o in c["options"]]]
    require(
        not any(unsafe(x) for x in texts)
        and c["stem_md"].strip()
        and all(o["markdown"].strip() for o in c["options"])
    )
    require(
        all(
            not re.search(r"(?i)<[!/a-z][^>]*>|https?:|javascript:|data:|www\.|\]\(", x)
            for x in c["private"].values()
        )
    )
    if c["attempt"] and c["attempt"]["answer"]:
        require(not unsafe(c["attempt"]["answer"]))
    assets = set(re.findall(r"asset:([A-Za-z0-9_-]+)", "\n".join(texts)))
    require(assets == {i["asset_id"] for i in c["images"]} and len(assets) == len(c["images"]))
    images = {}
    total = 0
    for i in c["images"]:
        data, size = clean_image(i)
        total += size
        images[i["asset_id"]] = (i["mime"], data)
    require(max(total, sum(len(v[1]) for v in images.values())) <= 5242880, "too_large")
    public = {k: c[k] for k in wire.DEFS["PublicQuestion"]["required"] if k != "images"}
    public["images"] = [dict(asset_id=k, mime=v[0]) for k, v in images.items()]
    return (
        validate("PublicQuestion", public),
        c["private"],
        images,
        [c["question_id"], c["version"], c["child_key"]],
    )


def create_ticket(db, src, raw):
    create = validate("Create", parse(raw))
    require(jcs(create).encode() == raw, "invalid_request")
    require(create["source_app"] == src and create["target"]["app"] == APP, "service_denied")
    check_switch(src)
    digest = sha(raw)
    nav = create["nav_id"]
    # Decode and strip image metadata before obtaining any write lock.
    existing = one(
        db, "SELECT body_hash FROM integration_handoff WHERE source_app=:src AND request_id=:n", src=src, n=nav
    )
    if not existing:
        project(create)
    with immediate(db):
        row = one(db, "SELECT * FROM integration_handoff WHERE source_app=:src AND request_id=:n", src=src, n=nav)
        if row:
            require(hmac.compare_digest(row["body_hash"], digest), "idempotency_conflict")
            require(row["consumed_ms"] is None, "handoff_used")
            require(now() < row["expires_ms"], "handoff_expired")
            check_frozen(db, row)
            token = ticket(row)
            require(hmac.compare_digest(sha(token), row["ticket_hash"]), "handoff_used")
            return dict(handoff_id=token, expires_at=row["expires_ms"])
        user, _ = resolve(db, create["identity"])
        issued = create["issued_ms"]
        t = now()
        require(issued <= t + 60000, "clock_skew")
        require(t < issued + 300000, "handoff_expired")
        require(not one(db, "SELECT nav_id FROM integration_nav WHERE nav_id=:n", n=nav), "idempotency_conflict")
        token = ticket(dict(create, body_hash=digest))
        result = execute(
            db,
            """INSERT OR IGNORE INTO integration_handoff
        (ticket_hash,source_app,request_id,body_hash,user_key,nav_id,payload_json,issued_ms,expires_ms,proof_hash,epoch_hash,proof_expires_ms,identity_json,return_path,nav_expires_ms)
        VALUES(:h,:s,:n,:d,:u,:n,:j,:i,:e,:p,:ep,:pe,:ident,:r,:ne)""",
            h=sha(token),
            s=src,
            n=nav,
            d=digest,
            u=user_key(user.id),
            j=raw.decode(),
            i=issued,
            e=issued + 300000,
            p=create["proof_hash"],
            ep=create["epoch_hash"],
            pe=create["proof_expires_ms"],
            ident=jcs(create["identity"]),
            r=create["return_to"],
            ne=issued + 7200000,
        )
        require(result.rowcount == 1, "idempotency_conflict")
        return dict(handoff_id=token, expires_at=issued + 300000)


def conversation(db, uid, cid):
    conv = db.get(Conversation, cid, populate_existing=True)
    require(
        conv
        and conv.student_id == uid
        and conv.deleted_by_student_at is None
        and not conv.is_archived
        and conv.subject == "物理",
        "not_found",
    )
    return conv


def save_context(db, user, create, parts):
    public, private, images, resource = parts
    u = user_key(user.id)
    s = create["source_app"]
    resource = jcs(resource)
    cid = execute(
        db,
        """SELECT c.id FROM integration_context i JOIN conversations c ON i.conversation_id=c.id
      WHERE i.user_key=:u AND i.source_app=:s AND i.resource_key=:r AND c.student_id=:id AND c.subject='物理'
      AND c.is_archived=0 AND c.deleted_by_student_at IS NULL""",
        u=u,
        s=s,
        r=resource,
        id=user.id,
    ).scalar_one_or_none()
    if not cid:
        conv = Conversation(student_id=user.id, subject="物理")
        db.add(conv)
        db.flush()
        cid = conv.id
    execute(
        db,
        """INSERT INTO integration_context VALUES(:cid,:u,:s,:r,:j,:p,:ck,:n,:t)
      ON CONFLICT(conversation_id) DO UPDATE SET public_json=excluded.public_json,private_json=excluded.private_json,
      check_json=excluded.check_json,nav_id=excluded.nav_id,updated_ms=excluded.updated_ms""",
        cid=cid,
        u=u,
        s=s,
        r=resource,
        j=jcs(public),
        p=jcs(private) if private else None,
        ck=jcs(check_data(create)),
        n=create["nav_id"],
        t=now(),
    )
    execute(db, "DELETE FROM integration_image WHERE conversation_id=:c", c=cid)
    for k, (mime, data) in images.items():
        execute(
            db, "INSERT INTO integration_image VALUES(:c,:a,:m,:h,:d)", c=cid, a=k, m=mime, h=sha(data), d=data
        )
    return cid


def context_row(db, cid, *, for_guidance=False):
    if not cid or db.get_bind().dialect.name != "sqlite":
        return None
    if not one(db, "SELECT name FROM sqlite_master WHERE type='table' AND name='integration_context'"):
        return None
    columns = "conversation_id,user_key,source_app,public_json,check_json,nav_id"
    if for_guidance:
        columns += ",private_json"
    return one(db, f"SELECT {columns} FROM integration_context WHERE conversation_id=:c", c=cid)


def context_owner(db, uid, row):
    require(row and row["user_key"] == user_key(uid), "not_found")
    conversation(db, uid, row["conversation_id"])
    check = parse(row["check_json"])
    resolve(db, check["identity"], uid=uid, allowlist=False)
    return check


async def checked_context(db, uid, cid, *, generation=None, asking=False):
    row = context_row(db, cid)
    check = context_owner(db, uid, row)
    require(enabled(), "disabled")
    resolve(db, check["identity"], uid=uid)
    if asking:
        require(generation == row["nav_id"], "version_changed")
        require(row["source_app"] != "hsp" or flag("RECEIPTS_ENABLED"), "disabled")
    # Call only at request boundaries. No uncommitted changes are permitted here.
    require(not db.new and not db.dirty and not db.deleted, "internal_error")
    db.commit()
    await wire.call(row["source_app"], "contexts/check", check, "Checked")
    fresh = context_row(db, cid, for_guidance=asking)
    context_owner(db, uid, fresh)
    require(fresh["nav_id"] == row["nav_id"], "version_changed")
    return fresh


def proof_valid(request, row, t):
    c = cookies(request)
    p = c.get(PREFIX + row["nav_id"])
    epoch = c.get(EPOCH)
    identity = parse(row["identity_json"])
    return bool(
        bridge(request)
        and row["proof_hash"]
        and p
        and identity["integration_auth"] == "campus"
        and extract_campus_epoch_tag(epoch) == campus_principal_tag(
            identity["campus_school_id"], identity["campus_external_id"]
        )
        and t < row["proof_expires_ms"]
        and hmac.compare_digest(sha(p), row["proof_hash"])
        and hmac.compare_digest(sha(epoch), row["epoch_hash"])
    )


def frame(db, n):
    validate("Uuid", n)
    a = one(db, "SELECT * FROM integration_nav WHERE nav_id=:n", n=n)
    b = one(db, "SELECT * FROM integration_handoff WHERE nav_id=:n", n=n)
    require(not (a and b), "invalid_transition")
    if a:
        require(now() < a["expires_ms"], "flow_expired")
        return a, a["path"], a["expires_ms"], True
    require(b and b["consumed_ms"] is not None, "not_found")
    require(now() < b["nav_expires_ms"] and b["result_json"], "flow_expired")
    return b, parse(b["result_json"])["path"], b["nav_expires_ms"], False


def check_parent(db, parent, owner, target, *, allowlist=True):
    # A previous consumption may have landed on this same conversation. It
    # remains a return frame even when a later ticket replaced its context.
    item, where, _, outbound = frame(db, parent)
    require(not outbound and item["user_key"] == owner and where == target.split("#")[0], "not_found")
    check_frozen(db, item, allowlist=allowlist)


def new_flow(db, request, response, target_path, *, row=None, back_id=None, nav_id=None, expiry=None):
    target, _, _ = path(target_path)
    require(target == STUDENT, "invalid_field")
    token = opaque()
    browser = cookies(request).get(FLOW) or opaque()
    t = now()
    th = row["ticket_hash"] if row and row.get("consumed_ms") is None and not back_id else None
    flow = validate(
        "Flow",
        dict(
            target_path=target_path,
            return_to=row["return_path"] if th else None,
            nav_id=nav_id,
            back_id=back_id,
            ticket_hash=th,
            identity=parse(row["identity_json"]) if row else None,
            nonce=opaque(),
        ),
    )
    target_hash = sha(jcs([target_path, th, nav_id, back_id]))
    expires = min(t + 300000, expiry or t + 300000)
    require(t < expires, "flow_expired")
    with immediate(db):
        execute(db, "DELETE FROM integration_flow WHERE expires_ms<=:t", t=t)
        old = one(
            db,
            "SELECT * FROM integration_flow WHERE browser_hash=:b AND target_hash=:h",
            b=sha(browser),
            h=target_hash,
        )
        if old:
            require(old["used_ms"] is None and not old["interactive_used"], "state_invalid")
            require(parse(old["flow_json"])["identity"] == flow["identity"], "identity_mismatch")
            expires = min(expires, old["expires_ms"])
        execute(
            db,
            """INSERT INTO integration_flow(resume_hash,browser_hash,target_hash,flow_json,expires_ms)
        VALUES(:r,:b,:h,:j,:e) ON CONFLICT(browser_hash,target_hash) DO UPDATE SET resume_hash=excluded.resume_hash,
        state_hash=NULL,flow_json=excluded.flow_json,expires_ms=excluded.expires_ms""",
            r=sha(token),
            b=sha(browser),
            h=target_hash,
            j=jcs(flow),
            e=expires,
        )
    cookie(response, FLOW, browser, 300)
    return token


def flow_auth(db, request, *, resume=None, state=None, interactive=False, new_state=None):
    browser = cookies(request).get(FLOW)
    require(browser, "state_invalid")
    token = validate("Opaque", resume or state)
    column = "resume_hash" if resume else "state_hash"
    with immediate(db):
        row = one(
            db,
            f"SELECT * FROM integration_flow WHERE {column}=:k AND browser_hash=:b",
            k=sha(token),
            b=sha(browser),
        )
        require(row and row["used_ms"] is None, "state_invalid")
        require(now() < row["expires_ms"], "flow_expired")
        flow = validate("Flow", parse(row["flow_json"]))
        if resume:
            require(
                get_settings().oidc_client_id == APP
                and get_settings().oidc_redirect_uri
                == origin(env("PUBLIC_ORIGIN")) + "/studyagent/api/auth/oidc/callback",
                "disabled",
            )
            require(not row["interactive_used"] and bool(row["silent_used"]) == interactive, "state_invalid")
            flow["nonce"] = opaque()
            field = "interactive_used" if interactive else "silent_used"
            execute(db, "UPDATE integration_flow SET state_hash=NULL WHERE browser_hash=:b", b=sha(browser))
            result = execute(
                db,
                f"UPDATE integration_flow SET {field}=1,state_hash=:s,flow_json=:j WHERE resume_hash=:r AND {field}=0",
                s=sha(new_state),
                j=jcs(flow),
                r=row["resume_hash"],
            )
        else:
            result = execute(
                db,
                "UPDATE integration_flow SET state_hash=NULL WHERE state_hash=:s AND used_ms IS NULL",
                s=sha(state),
            )
        require(result.rowcount == 1, "state_invalid")
        return row, flow


def terminate_flow(db, row):
    if row:
        with immediate(db):
            execute(
                db,
                """UPDATE integration_flow SET used_ms=:t
                WHERE resume_hash=:r AND used_ms IS NULL AND state_hash IS NULL""",
                t=now(),
                r=row["resume_hash"],
            )


def finish_flow(db, row, flow, claims):
    from backend.services.integration_identity import identity

    with immediate(db):
        require(
            execute(
                db,
                "UPDATE integration_flow SET used_ms=:t WHERE resume_hash=:r AND used_ms IS NULL AND expires_ms>:t AND state_hash IS NULL",
                t=now(),
                r=row["resume_hash"],
            ).rowcount
            == 1,
            "flow_expired",
        )
        user, _ = resolve(
            db, identity("oidc", claims["sub"]), username=claims.get("preferred_username"), allowlist=False
        )
        dest = flow["target_path"]
        if flow["ticket_hash"]:
            item = one(db, "SELECT * FROM integration_handoff WHERE ticket_hash=:h", h=flow["ticket_hash"])
            require(item and item["consumed_ms"] is None and now() < item["expires_ms"], "handoff_expired")
            check_switch(item["source_app"])
            token = ticket(item)
            require(hmac.compare_digest(sha(token), item["ticket_hash"]), "handoff_used")
            dest += f"?handoff_id={token}&nav_id={item['nav_id']}&return_to=" + quote(item["return_path"], safe="")
        elif flow["nav_id"] or flow["back_id"]:
            param = "nav_id" if flow["nav_id"] else "back_id"
            item, expected, _, outbound = frame(db, flow[param])
            require(expected == dest and outbound == bool(flow["back_id"]), "state_invalid")
            base, frag, anchor = dest.partition("#")
            dest = base + ("&" if "?" in base else "?") + param + "=" + flow[param] + frag + anchor
        if flow["identity"]:
            require(
                check_frozen(db, item, allowlist=False).id == user.id
                and parse(item["identity_json"]) == flow["identity"],
                "identity_mismatch",
            )
        _, params, _ = path(flow["target_path"])
        if "c" in params:
            conversation(db, user.id, int(params["c"]))
    return user, origin(env("PUBLIC_ORIGIN")) + dest


def _validate_consumption(db, h, body):
    row = one(db, "SELECT * FROM integration_handoff WHERE ticket_hash=:h", h=h)
    require(row, "not_found")
    t = now()
    if row["consumed_ms"] is not None:
        require(
            t < row["consumed_ms"] + 300000 and row["consume_hash"] == sha(jcs(body)) and row["result_json"],
            "handoff_used",
        )
    else:
        require(t < row["expires_ms"], "handoff_expired")
    require(
        row["nav_id"] == body["nav_id"] == body["consume_id"]
        and body["target_path"] == STUDENT
        and body["return_to"] == row["return_path"],
        "invalid_transition",
    )
    check_switch(row["source_app"])
    return row, check_frozen(db, row)


def _revoke_delivery(db, family, uid, access_jti, scope):
    # Use the reservation we already have. In particular, never require another
    # SQLite read or write before attempting compensation after a failed commit.
    try:
        auth_service.revoke_delivery(uid, family, access_jti)
    except Exception:
        with immediate(db):
            execute(
                db, """UPDATE integration_family_cleanup SET due_ms=0
                WHERE family_id=:f AND store_scope=:scope AND state='pending'""",
                f=family, scope=scope,
            )
        raise
    with immediate(db):
        execute(
            db, """UPDATE integration_family_cleanup SET state='revoked', due_ms=:until
            WHERE family_id=:f AND store_scope=:scope""",
            f=family, scope=scope, until=now() + auth_service.refresh_ttl * 1000,
        )


def retry_family_cleanup(db):
    scope = auth_service.family_store_scope()
    # Claim expired rows against the same deadline as confirmation. Never hold
    # a SQLite write lock across a store call. A crash leaves a retryable row.
    with immediate(db):
        due = execute(
            db, """UPDATE integration_family_cleanup SET due_ms=0 WHERE family_id IN (
            SELECT family_id FROM integration_family_cleanup
            WHERE store_scope=:scope AND state='pending' AND due_ms<=:t ORDER BY due_ms LIMIT 16)
            RETURNING family_id,user_id,access_jti""",
            scope=scope, t=now(),
        ).all()
    for family, uid, access_jti in due:
        try:
            _revoke_delivery(db, family, uid, access_jti, scope)
        except Exception:
            db.rollback()
            logger.warning("Handoff family cleanup deferred")
            break


def _issue_delivery(db, user, external_id, epoch):
    family = str(uuid4())
    uid, scope = user.id, auth_service.family_store_scope()
    access_jti = None

    def prepare(jti):
        nonlocal access_jti
        access_jti = jti
        due = now() + 120000
        with immediate(db):
            execute(
                db, """INSERT INTO integration_family_cleanup
                (family_id,user_id,access_jti,store_scope,due_ms) VALUES(:f,:u,:j,:scope,:due)""",
                f=family, u=uid, j=jti, scope=scope, due=due,
            )
        return due

    try:
        tokens = auth_service.issue_token_pair(
            user, family_id=family, prepare_delivery=prepare, **login_claims("campus", external_id, campus_epoch=epoch)
        )
        delivery = validate("Delivery", dict(app=APP, **tokens))
        with immediate(db):
            t = now()
            confirmed = execute(
                db, """UPDATE integration_family_cleanup SET state='confirmed', due_ms=:until
                WHERE family_id=:f AND store_scope=:scope AND state='pending' AND due_ms>:t""",
                f=family, scope=scope, t=t, until=t + auth_service.refresh_ttl * 1000,
            )
            require(confirmed.rowcount == 1, "login_required")
        return delivery
    except Exception:
        if access_jti:
            try:
                _revoke_delivery(db, family, uid, access_jti, scope)
            except Exception:
                db.rollback()
                logger.warning("Handoff family cleanup deferred")
        raise


async def consume(db, request, response, uid, claims, token, body):
    h = sha(validate("Opaque", token))
    row, user = _validate_consumption(db, h, body)
    same = uid == user.id
    if same:
        session_identity(db, uid, claims)
    replay = row["consumed_ms"] is not None
    if not same and (replay or not proof_valid(request, row, now())):
        require_oidc_recovery(db, row, user)
        dest = parse(row["result_json"])["path"] if replay else STUDENT
        resume = new_flow(
            db,
            request,
            response,
            dest,
            row=row,
            nav_id=row["nav_id"],
            expiry=row["consumed_ms"] + 300000 if replay else row["expires_ms"],
        )
        raise Fault("identity_mismatch" if uid else "login_required", resume)
    if replay:
        result = parse(row["result_json"])
        cid = int(path(result["path"])[1]["c"])
        ctx = await checked_context(db, uid, cid)
        require(ctx["nav_id"] == row["nav_id"], "version_changed")
        cookie(response, PREFIX + row["nav_id"])
        return result
    create = parse(row["payload_json"])
    parts = project(create)
    db.commit()
    await wire.call(row["source_app"], "contexts/check", check_data(create), "Checked")
    # Family state can use Redis. Never wait for that store under SQLite’s write lock.
    if same:
        require(auth_service.is_active_session(db, uid, claims), "login_required")
    with immediate(db):
        locked, user = _validate_consumption(db, h, body)
        require(locked["consumed_ms"] is None and locked["body_hash"] == row["body_hash"], "handoff_used")
        if same:
            require(uid == user.id, "login_required")
            session_identity(db, uid, claims)
        else:
            require(proof_valid(request, locked, now()), "login_required")
        cid = save_context(db, user, create, parts)
        result = dict(
            path=STUDENT + "?c=" + str(cid), nav_id=body["nav_id"], return_to=body["return_to"], session=None
        )
        cas = execute(
            db,
            """UPDATE integration_handoff SET consumed_ms=:t,consume_id=nav_id,consume_hash=:digest,
        payload_json=NULL,proof_hash=NULL,epoch_hash=NULL,proof_expires_ms=NULL,result_json=:j
        WHERE ticket_hash=:h AND consumed_ms IS NULL AND expires_ms>:t"""
            + ("" if same else " AND proof_hash=:p AND epoch_hash=:e AND proof_expires_ms>:t"),
            t=now(),
            digest=sha(jcs(body)),
            j=jcs(result),
            h=h,
            p=row["proof_hash"],
            e=row["epoch_hash"],
        )
        require(cas.rowcount == 1, "handoff_expired")
    cookie(response, PREFIX + row["nav_id"])
    if not same:
        try:
            if uid:
                auth_service.revoke_family(uid, claims["family_id"])
            result["session"] = _issue_delivery(db, user, create["identity"]["campus_external_id"], cookies(request)[EPOCH])
        except Exception:
            raise Fault("login_required") from None
    return result


async def open_link(db, request, response, uid, claims, body):
    from backend.services.integration_search import recommend, source

    target = body["target"]
    ref = validate("SARef", body["source"])
    peer = target["app"]
    require(peer in ("hsp", "edusimu"))
    require(enabled() and flag("HANDOFF_ENABLED") and flag("RECOMMENDATIONS_ENABLED"), "disabled")
    local_key()
    identity = session_identity(db, uid, claims)
    u = user_key(uid)
    digest = sha(jcs(dict(body, parent_id=body.get("parent_id"))))
    rid = body["request_id"]
    query = "SELECT * FROM integration_nav WHERE user_key=:u AND request_id=:rid"
    old = one(db, query, u=u, rid=rid)
    if old:
        require(old["input_hash"] == digest, "idempotency_conflict")
    cards = await recommend(db, uid, ref)
    kind, id_field = ("questions", "question_id") if peer == "hsp" else ("animations", "animation_id")
    require(
        any(c[id_field] == target[id_field] and c["version"] == target["version"] for c in cards[kind]),
        "version_changed",
    )
    c = cookies(request)
    epoch = c.get(EPOCH)
    can_prove = bool(bridge(request) and identity["integration_auth"] == "campus"
                     and extract_campus_epoch_tag(epoch) == campus_principal_tag(
                         identity["campus_school_id"], identity["campus_external_id"]))
    require(auth_service.is_active_session(db, uid, claims), "login_required")
    with immediate(db):
        require(source(db, uid, ref)[0], "subject_denied")
        require(
            identity == session_identity(db, uid, claims),
            "identity_mismatch",
        )
        parent = body.get("parent_id")
        if parent:
            check_parent(db, parent, u, body["return_to"])
        old = one(db, query, u=u, rid=rid)
        if old:
            require(old["input_hash"] == digest, "idempotency_conflict")
            require(old["create_json"] and now() < old["issued_ms"] + 300000, "handoff_expired")
            create = parse(old["create_json"])
            require(
                create["identity"] == identity
                and (not create["epoch_hash"] or (can_prove and sha(epoch) == create["epoch_hash"])),
                "identity_mismatch",
            )
        else:
            t = now()
            nav = str(uuid4())
            proof_hash = epoch_hash = expires = None
            if can_prove and sum(k.startswith(PREFIX) for k in c) < 5:
                epoch_hash = sha(epoch)
                proof_hash = sha(prf(local_key(), "proof-v1", APP, peer, nav, t, epoch_hash))
                expires = t + 120000
            create = validate(
                "Create",
                dict(
                    v=1,
                    request_id=nav,
                    source_app=APP,
                    identity=identity,
                    subject="physics",
                    source=ref,
                    target=target,
                    nav_id=nav,
                    return_to=body["return_to"],
                    issued_ms=t,
                    proof_hash=proof_hash,
                    epoch_hash=epoch_hash,
                    proof_expires_ms=expires,
                    context=None,
                ),
            )
            execute(
                db,
                """INSERT INTO integration_nav VALUES(:n,:u,:rid,:i,:d,:p,:parent,:target,:j,:t,:expires)""",
                n=nav,
                u=u,
                rid=rid,
                i=jcs(identity),
                d=digest,
                p=body["return_to"],
                parent=parent,
                target=jcs(target),
                j=jcs(create),
                t=t,
                expires=t + 7200000,
            )
    nav = create["nav_id"]
    t = create["issued_ms"]
    dest = (
        "/physics/app?start_question=" + target[id_field] + "&"
        if peer == "hsp"
        else "/edusimu/animations/" + str(target[id_field]) + "?"
    )
    tail = "&nav_id=" + nav + "&return_to=" + quote(create["return_to"], safe="")
    prefix = origin(env("PUBLIC_ORIGIN")) + dest + "handoff_id="
    require(len(prefix) + 43 + len(tail) <= 4096)
    result = await wire.call(peer, "handoffs", jcs(create), "Created")
    require(result["expires_at"] == t + 300000 and now() < result["expires_at"], "handoff_expired")
    if create["proof_hash"]:
        ttl = (create["proof_expires_ms"] - now()) // 1000
        if ttl > 0:
            proof = prf(local_key(), "proof-v1", APP, peer, nav, t, create["epoch_hash"])
            require(sha(proof) == create["proof_hash"], "identity_mismatch")
            cookie(response, PREFIX + nav, proof, min(ttl, 120))
    return validate(
        "Opened", dict(nav_id=nav, expires_at=result["expires_at"], url=prefix + result["handoff_id"] + tail)
    )
