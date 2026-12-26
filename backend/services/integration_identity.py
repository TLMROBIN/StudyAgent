"""Resolve immutable local student IDs. Never provision or bind during handoff."""

import logging
import os
import stat
from pathlib import Path
from threading import RLock

from sqlalchemy import select

from backend.config import get_settings
from backend.models.integration import execute
from backend.models.user import CampusIdentity, User, UserRole
from backend.services.integration_protocol import (
    APP,
    Fault,
    env,
    jcs,
    parse,
    require,
    sha,
    validate,
)

_snapshots = {}
_lock = RLock()


def user_key(uid):
    return sha(jcs([env("SCHOOL_ID"), APP, str(uid)]))


def route_key(i):
    pair = (
        (i["oidc_issuer"], i["expected_subject"])
        if i["integration_auth"] == "oidc"
        else (i["campus_school_id"], i["campus_external_id"])
    )
    return "auto:" + sha(jcs([i["school_id"], i["integration_auth"], *pair]))


def _directory():
    name = env("IDENTITY_FILE")
    if not name:
        return []
    path = Path(name)
    require(path.is_absolute(), "identity_unbound")
    with _lock:
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
                info = os.fstat(f.fileno())
                require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600, "identity_unbound")
                stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
                if name in _snapshots and _snapshots[name][0] == stamp:
                    data = _snapshots[name][1]
                else:
                    data = validate("IdentityFile", parse(f.read()))
                    rows = data["rows"]
                    for col in (
                        "expected_user_key",
                        "local_user_id",
                        "expected_subject",
                        "oidc_username",
                        "campus_external_id",
                    ):
                        fields = [r[col] for r in rows if r[col] is not None]
                        require(len(fields) == len(set(fields)), "identity_unbound")
                    for r in rows:
                        uid = r["local_user_id"]
                        require(
                            uid.isascii() and uid.isdigit() and 0 < int(uid) < 2**53 and str(int(uid)) == uid,
                            "identity_unbound",
                        )
                        require(
                            r["campus_school_id"] in (None, get_settings().campus_sso_school_id),
                            "identity_unbound",
                        )
            require(
                data["school_id"] == env("SCHOOL_ID") and data["issuer"] == get_settings().oidc_issuer,
                "identity_unbound",
            )
            _snapshots[name] = (stamp, data)
            return data["rows"]
        except FileNotFoundError:
            if name in _snapshots:
                logging.getLogger(__name__).error(
                    "integration identity file unavailable, retaining prior constraints"
                )
                return _snapshots[name][1]["rows"]
            return []
        except (OSError, ValueError, Fault):
            raise Fault("identity_unbound") from None


def student(db, uid, *, chat=True, integration_auth=None):
    user = db.get(User, uid, populate_existing=True)
    require(
        user and user.role == UserRole.STUDENT and user.is_active and user.graduated_at is None, "identity_unbound"
    )
    if chat:
        require(not user.chat_banned, "forbidden")
        # A verified federated identity uses its provider's password policy.
        require(not user.must_change_password or integration_auth in ("oidc", "campus"), "forbidden")
    return user


def lookup_binding(db, channel, identifier=None, uid=None):
    settings = get_settings()
    if channel == "campus":
        require(settings.campus_sso_school_id, "identity_unbound")
        stmt = select(CampusIdentity.user_id, CampusIdentity.external_id).where(
            CampusIdentity.school_id == settings.campus_sso_school_id
        )
        stmt = (
            stmt.where(CampusIdentity.user_id == uid)
            if uid
            else stmt.where(CampusIdentity.external_id == identifier)
        )
        rows = db.execute(stmt).all()
    else:
        require(settings.oidc_issuer, "identity_unbound")
        clause = "local_user_id=:value" if uid else "subject=:value"
        rows = execute(
            db,
            "SELECT local_user_id,subject FROM integration_oidc_binding WHERE school_id=:s AND issuer=:issuer AND "
            + clause,
            s=env("SCHOOL_ID"),
            issuer=settings.oidc_issuer,
            value=uid or identifier,
        ).all()
    require(len(rows) <= 1 and (not rows or bool(rows[0][1])), "identity_unbound")
    return rows[0] if rows else None


def resolve(db, i, *, uid=None, allowlist=True, username=None):
    validate("Identity", i)
    settings = get_settings()
    school = env("SCHOOL_ID")
    require(i["school_id"] == school, "identity_unbound")
    require(
        i["oidc_issuer"] in (None, settings.oidc_issuer)
        and i["campus_school_id"] in (None, settings.campus_sso_school_id),
        "identity_unbound",
    )
    auto = i["expected_user_key"].startswith("auto:")
    if auto:
        require(i["expected_user_key"] == route_key(i), "identity_unbound")
    matches = set()
    if uid:
        matches.add(uid)
    directory = _directory()
    for channel, field in (("oidc", "expected_subject"), ("campus", "campus_external_id")):
        if i[field]:
            binding = lookup_binding(db, channel, i[field])
            if binding:
                matches.add(binding[0])
    found = [
        r
        for r in directory
        if int(r["local_user_id"]) in matches
        or any(i[k] and r[k] == i[k] for k in ("expected_user_key", "expected_subject", "campus_external_id"))
        or (username and r["oidc_username"] == username)
    ]
    require(len(found) <= 1, "identity_unbound")
    row = found[0] if found else None
    if row:
        matches.add(int(row["local_user_id"]))
        if username:
            require(row["oidc_username"] in (None, username), "identity_unbound")
        for field in ("expected_user_key", "expected_subject", "campus_school_id", "campus_external_id"):
            if not auto or (field != "expected_user_key" and i[field] is not None):
                require(i[field] == row[field], "identity_unbound")
    require(len(matches) == 1, "identity_unbound")
    uid = matches.pop()
    for channel, field in (("oidc", "expected_subject"), ("campus", "campus_external_id")):
        expected = row[field] if row else i[field]
        if expected:
            forward = lookup_binding(db, channel, expected)
            reverse = lookup_binding(db, channel, uid=uid)
            require(
                (forward == reverse and forward and tuple(forward) == (uid, expected))
                or (row and not forward and not reverse and channel == "oidc"),
                "identity_unbound",
            )
    if allowlist:
        require(
            env("USER_KEYS") == "*" or row and row["expected_user_key"] in env("USER_KEYS").split(","), "disabled"
        )
    return student(db, uid, chat=allowlist, integration_auth=i["integration_auth"]), row


def identity(channel, sub):
    require(channel in ("oidc", "campus") and type(sub) is str and sub, "identity_unbound")
    i = dict(
        school_id=env("SCHOOL_ID"),
        integration_auth=channel,
        expected_subject=sub if channel == "oidc" else None,
        oidc_issuer=get_settings().oidc_issuer if channel == "oidc" else None,
        campus_school_id=get_settings().campus_sso_school_id if channel == "campus" else None,
        campus_external_id=sub if channel == "campus" else None,
    )
    return dict(i, expected_user_key=route_key(i))


def session_identity(db, uid, claims, *, allowlist=True):
    channel = claims.get("integration_auth")
    require(claims.get("local_user_id") == uid and channel in ("campus", "oidc"), "identity_unbound")
    i = identity(channel, claims.get("integration_sub"))
    require(claims.get("integration_authority") == (i["oidc_issuer"] or i["campus_school_id"]), "identity_unbound")
    _, row = resolve(db, i, uid=uid, allowlist=allowlist)
    if row:
        for k in ("expected_user_key", "expected_subject", "campus_school_id", "campus_external_id"):
            i[k] = row[k]
        i["oidc_issuer"] = get_settings().oidc_issuer if row["expected_subject"] else None
    return i


def login_claims(channel, sub):
    return dict(
        integration_auth=channel,
        integration_sub=sub,
        integration_authority=get_settings().oidc_issuer
        if channel == "oidc"
        else get_settings().campus_sso_school_id,
    )


def refresh_claims(db, user, claims):
    extra = {
        k: claims[k]
        for k in ("local_user_id", "integration_auth", "integration_sub", "integration_authority", "handoff_delivery")
        if k in claims
    }
    if "integration_auth" in extra and user.role == UserRole.STUDENT and env("SCHOOL_ID"):
        session_identity(db, user.id, claims, allowlist=False)
    return extra
