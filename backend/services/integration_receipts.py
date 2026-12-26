"""First-visible evidence and durable, versioned delivery. No Celery dependency."""

import asyncio
import logging
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from backend.database import SessionLocal
from backend.models.integration import execute, immediate, one
from backend.services import integration_protocol as wire
from backend.services.integration_identity import resolve, user_key
from backend.services.integration_protocol import (
    Fault,
    enabled,
    flag,
    jcs,
    now,
    parse,
    require,
    validate,
)
from backend.services.integration_service import conversation, retry_family_cleanup

logger = logging.getLogger(__name__)
ZONE = ZoneInfo("Asia/Shanghai")


def allocate(db, ctx):
    if ctx["source_app"] != "hsp":
        return None
    require(enabled() and flag("RECEIPTS_ENABLED"), "disabled")
    check = parse(ctx["check_json"])
    hint = str(uuid4())
    ref = validate(
        "HintRef",
        dict(
            identity=check["identity"],
            question_id=check["source"]["question_id"],
            version=check["version"],
            child_key=check["child_key"],
        ),
    )
    execute(
        db,
        "INSERT INTO integration_hint VALUES(:h,:u,:c,NULL,:r,:t)",
        h=hint,
        u=ctx["user_key"],
        c=ctx["conversation_id"],
        r=jcs(ref),
        t=now(),
    )
    db.commit()
    return hint


def clock(db, uid):
    require(enabled() and flag("RECEIPTS_ENABLED"), "disabled")
    sample, t = str(uuid4()), now()
    execute(db, "INSERT INTO integration_clock VALUES(:s,:u,:t)", s=sample, u=user_key(uid), t=t)
    db.commit()
    return dict(sample_id=sample, server_ms=t)


def interval(g, r, s, evidence):
    delta = evidence["elapsed_ms"]
    rtt = evidence["rtt_ms"]
    valid = (
        s is not None
        and s <= r
        and rtt <= 2000
        and delta <= 300000
        and abs(evidence["wall_delta_ms"] - delta) <= 1000
    )
    lo, hi = (max(g, s + delta - 1000), min(r, s + rtt + delta + 1000)) if valid else (g, r)
    if lo > hi:
        return None, None, None

    def day(t):
        return datetime.fromtimestamp(t // 1000, ZONE).date().isoformat()

    return lo, hi, day(lo) if valid and day(lo) == day(hi) else None


def shown(db, uid, hint, evidence):
    validate("Uuid", hint)
    validate("Shown", evidence)
    u = user_key(uid)
    event = evidence["event_id"]
    r = now()
    with immediate(db):
        h = one(db, "SELECT * FROM integration_hint WHERE hint_id=:h AND user_key=:u", h=hint, u=u)
        require(h, "not_found")
        old = one(db, "SELECT * FROM integration_shown WHERE event_id=:e", e=event)
        if old:
            require(
                old["user_key"] == u and old["hint_id"] == hint and old["evidence_json"] == jcs(evidence),
                "idempotency_conflict",
            )
            return dict(event_id=event, status=parse(old["receipt_json"])["status"], revision=old["revision"])
        conversation(db, uid, h["conversation_id"])
        ref = validate("HintRef", parse(h["ref_json"]))
        resolve(db, ref["identity"], uid=uid, allowlist=False)
        sample = one(
            db,
            "SELECT server_ms FROM integration_clock WHERE sample_id=:s AND user_key=:u",
            s=evidence["sample_id"],
            u=u,
        )
        lo, hi, day = interval(h["generated_ms"], r, sample and sample["server_ms"], evidence)
        result = dict(event_id=event, revision=1, status="confirmed" if day else "pending")
        receipt = validate(
            "Receipt", dict(**result, **ref, hint_id=hint, earliest_ms=lo, latest_ms=hi, day=day, received_ms=r)
        )
        execute(
            db,
            "INSERT INTO integration_shown VALUES(:e,1,:u,:h,:q,:v,:c,:d,:j,:proof,:t)",
            e=event,
            u=u,
            h=hint,
            q=ref["question_id"],
            v=ref["version"],
            c=ref["child_key"],
            d=day,
            j=jcs(receipt),
            proof=jcs(evidence),
            t=r,
        )
        execute(db, "INSERT INTO integration_outbox(event_id,revision,next_ms) VALUES(:e,1,:t)", e=event, t=r)
        return result


def correct(db, event, revision, *, sample_id):
    """Operator-only correction from a newly verified server clock sample.

    Preserve the original client submission. Recompute the interval from the
    same measured deltas, recording the evidence and prior bounds atomically.
    """
    from backend.models.audit_log import AuditLog

    validate("Uuid", event)
    validate("Uuid", sample_id)
    with immediate(db):
        stored = one(db, "SELECT * FROM integration_shown WHERE event_id=:e", e=event)
        require(stored, "not_found")
        previous = parse(stored["receipt_json"])
        require(stored["revision"] == revision, "idempotency_conflict")
        proof = parse(stored["evidence_json"])
        require(proof["sample_id"] == sample_id, "invalid_transition")
        observation = one(
            db,
            """SELECT h.generated_ms,c.server_ms FROM integration_hint h
            JOIN integration_clock c ON c.user_key=h.user_key
            WHERE h.hint_id=:h AND h.user_key=:u AND c.sample_id=:s""",
            h=stored["hint_id"],
            u=stored["user_key"],
            s=sample_id,
        )
        require(observation, "not_found")
        lo, hi, day = interval(observation["generated_ms"], stored["received_ms"], observation["server_ms"], proof)
        fields = dict(earliest_ms=lo, latest_ms=hi, day=day, status="confirmed" if day else "pending")
        if all(previous[k] == v for k, v in fields.items()):
            return revision
        new = validate("Receipt", dict(previous, **fields, revision=revision + 1))
        db.add(
            AuditLog(
                action="integration_clock_correction",
                target_type="integration_shown",
                target_id=event,
                detail=dict(
                    sample_id=sample_id,
                    server_ms=observation["server_ms"],
                    revision=revision,
                    prior={k: previous[k] for k in fields},
                    updated=fields,
                ),
            )
        )
        for result in (
            execute(
                db,
                """UPDATE integration_shown SET revision=revision+1,day=:d,receipt_json=:j
                WHERE event_id=:e AND revision=:n""",
                d=day,
                j=jcs(new),
                e=event,
                n=revision,
            ),
            execute(
                db,
                """UPDATE integration_outbox SET revision=revision+1,next_ms=:t,attempts=0,sent_ms=NULL,last_error=NULL
                WHERE event_id=:e AND revision=:n""",
                t=now(),
                e=event,
                n=revision,
            ),
        ):
            require(result.rowcount == 1, "idempotency_conflict")
        return revision + 1


def cleanup(db):
    t = now()
    with immediate(db):
        execute(
            db, "DELETE FROM integration_family_cleanup WHERE state IN ('confirmed','revoked') AND due_ms<=:t",
            t=t,
        )
        for table in ("nonce", "flow"):
            execute(db, f"DELETE FROM integration_{table} WHERE expires_ms<=:t", t=t)
        execute(db, "DELETE FROM integration_clock WHERE server_ms<=:t", t=t - 86400000)
        execute(
            db,
            "UPDATE integration_handoff SET proof_hash=NULL,epoch_hash=NULL,proof_expires_ms=NULL,payload_json=NULL WHERE expires_ms<=:t AND payload_json IS NOT NULL",
            t=t,
        )
        execute(
            db,
            "UPDATE integration_nav SET create_json=NULL WHERE issued_ms<=:t AND create_json IS NOT NULL",
            t=t - 300000,
        )
        execute(
            db,
            "UPDATE integration_nav SET path='',target_key='',parent_id=NULL WHERE expires_ms<=:t AND path<>''",
            t=t,
        )
        execute(
            db,
            "UPDATE integration_handoff SET result_json=NULL,return_path=NULL WHERE nav_expires_ms<=:t AND return_path IS NOT NULL",
            t=t,
        )
        for table in ("nav", "handoff"):
            execute(db, f"DELETE FROM integration_{table} WHERE issued_ms<=:t", t=t - 86400000)


def _retry_families():
    with SessionLocal() as db:
        retry_family_cleanup(db)


async def deliver():
    await asyncio.to_thread(_retry_families)
    with SessionLocal() as db:
        cleanup(db)
        if not enabled() or not flag("RECEIPTS_ENABLED"):
            return
        due = (
            execute(
                db,
                """SELECT o.*,s.receipt_json,s.user_key FROM integration_outbox o JOIN integration_shown s
        ON o.event_id=s.event_id AND o.revision=s.revision WHERE o.sent_ms IS NULL AND o.next_ms<=:t ORDER BY next_ms LIMIT 50""",
                t=now(),
            )
            .mappings()
            .all()
        )
    for row in due:
        event, revision = row["event_id"], row["revision"]
        try:
            with SessionLocal() as db:
                user, _ = resolve(db, parse(row["receipt_json"])["identity"])
                require(row["user_key"] == user_key(user.id), "identity_mismatch")
            ack = await wire.call("hsp", "hints/shown", row["receipt_json"], "Ack")
            require(ack["event_id"] == event and ack["revision"] >= revision, "upstream_error")
            error = None
        except Fault as exc:
            error = exc
        t = now()
        attempts = row["attempts"] + 1
        next_ms = t + 1000 * min(3600, 2 ** min(12, attempts))
        if error and error.status < 500 and error.status != 429 and error.code not in ("clock_skew", "disabled"):
            next_ms = 2**53 - 1
            logger.error("integration receipt quarantined: %s", error.code)
        with SessionLocal() as db, immediate(db):
            execute(
                db,
                """UPDATE integration_outbox SET attempts=:a,next_ms=:n,sent_ms=:s,last_error=:err
            WHERE event_id=:e AND revision=:rev AND sent_ms IS NULL""",
                a=attempts,
                n=next_ms,
                s=None if error else t,
                err=error.code if error else None,
                e=event,
                rev=revision,
            )


async def loop(job, seconds):
    while True:
        try:
            await job()
        except Exception:
            logger.warning("integration job paused: %s", job.__name__)
        await asyncio.sleep(seconds)


def start():
    from backend.services.integration_search import sync

    return [
        asyncio.create_task(loop(job, period), name="integration_" + job.__name__)
        for job, period in ((deliver, 15), (sync, 60))
    ]
