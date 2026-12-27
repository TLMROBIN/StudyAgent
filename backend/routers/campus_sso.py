"""Browser handoff for the school's token-based login."""
from dataclasses import asdict
from html import escape
import json
import secrets
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from backend.config import Settings, get_settings
from backend.dependencies import DbSession
from backend.models.user import UserRole
from backend.security import decode_token
from backend.services import integration_service as link
from backend.services.auth_service import auth_service
from backend.services.integration_identity import campus_principal_tag, login_claims
from backend.services.campus_sso import (
    CampusProfile,
    CampusSsoError,
    CampusSsoUnavailable,
    configured,
    resolve_campus_user,
    verify_campus_token,
)
from backend.services.store_service import store

router = APIRouter(tags=["auth"])
_COOKIE = "studyagent_campus_sso"
_PENDING_SECONDS = 120
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"}


def _base() -> str:
    return get_settings().web_base_path.rstrip("/")


def _confirm_path(request: Request) -> str:
    entry = "/api/auth/campus" if request.url.path.startswith("/api/auth/campus") else "/sso"
    return f"{_base()}{entry}/confirm"


def _page(content: str, *, status_code: int = 200, nonce: str | None = None) -> HTMLResponse:
    policy = "default-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    if nonce:
        policy += f"; script-src 'nonce-{nonce}'"
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>StudyAgent 中台登录</title><main><h1>StudyAgent 中台登录</h1>'
        f'{content}</main></html>',
        status_code=status_code,
        headers={**_HEADERS, "Content-Security-Policy": policy},
    )


def _unavailable() -> HTMLResponse:
    return _page("<p>中台登录暂不可用，请从原统一平台进入。</p>", status_code=503)


def _can_accept(request: Request, settings: Settings) -> bool:
    return configured(settings) and (link.browser_is_secure(request) or (
        request.url.scheme == "http" and settings.campus_sso_allow_http
    ))


@router.get("/sso", include_in_schema=False, response_model=None)
@router.get("/api/auth/campus", include_in_schema=False, response_model=None)
def campus_callback(request: Request) -> HTMLResponse | RedirectResponse:
    settings = get_settings()
    if not _can_accept(request, settings):
        return _unavailable()
    secure = link.browser_is_secure(request)
    confirm = "campus/confirm" if request.url.path == "/api/auth/campus" else "sso/confirm"

    token_values = request.query_params.getlist("token")
    token = token_values[0] if len(token_values) == 1 else ""
    try:
        profile = verify_campus_token(token, settings)
    except CampusSsoError as exc:
        error = "unavailable" if isinstance(exc, CampusSsoUnavailable) else "invalid"
        response = RedirectResponse(f"{confirm}?error={error}", status_code=303, headers=_HEADERS)
        response.delete_cookie(_COOKIE, path=_confirm_path(request), secure=secure, httponly=True, samesite="lax")
        return response

    ticket = secrets.token_urlsafe(32)
    store.set(f"campus-sso:pending:{ticket}", json.dumps(asdict(profile)), ttl_seconds=_PENDING_SECONDS)
    response = RedirectResponse(confirm, status_code=303, headers=_HEADERS)
    response.set_cookie(
        _COOKIE, ticket, max_age=_PENDING_SECONDS, path=_confirm_path(request),
        secure=secure, httponly=True, samesite="lax",
    )
    return response


@router.get("/sso/confirm", include_in_schema=False)
@router.get("/api/auth/campus/confirm", include_in_schema=False)
def campus_confirmation(request: Request) -> HTMLResponse:
    if not _can_accept(request, get_settings()):
        return _unavailable()
    if request.query_params.get("error") == "unavailable":
        return _unavailable()
    ticket = request.cookies.get(_COOKIE, "")
    pending = store.get(f"campus-sso:pending:{ticket}") if ticket else None
    if not pending or request.query_params.get("error"):
        return _page(f"<p>{link.CAMPUS_REOPEN}</p>", status_code=401)

    name = escape(json.loads(pending)["name"])
    nonce = secrets.token_urlsafe(24)
    return _page(
        f"<p>以 <strong>{name}</strong> 的身份进入 StudyAgent。</p>"
        '<form method="post">'
        f'<input type="hidden" name="confirmation" value="{escape(ticket, quote=True)}">'
        '<input type="hidden" name="refresh_token"><button type="submit">进入 StudyAgent</button></form>'
        f'<script nonce="{nonce}">'
        'const form = document.forms[0];'
        'form.addEventListener("submit", () => {'
        'try { form.elements.refresh_token.value = localStorage.getItem("studyagent-refresh-token") || ""; }'
        'catch (_) {} });</script>',
        nonce=nonce,
    )


@router.post("/sso/confirm", include_in_schema=False)
@router.post("/api/auth/campus/confirm", include_in_schema=False)
def campus_complete(
    request: Request, db: DbSession, confirmation: Annotated[str, Form()] = "",
    refresh_token: Annotated[str, Form()] = "",
) -> HTMLResponse:
    settings = get_settings()
    if not _can_accept(request, settings):
        return _unavailable()
    ticket = request.cookies.get(_COOKIE, "")
    if not ticket or not secrets.compare_digest(ticket.encode(), confirmation.encode()):
        return _page(f"<p>{link.CAMPUS_REOPEN}</p>", status_code=403)
    key = f"campus-sso:pending:{ticket}"
    pending = store.take(key)
    if not pending:
        return _page(f"<p>{link.CAMPUS_REOPEN}</p>", status_code=401)
    record = json.loads(pending)
    profile = CampusProfile(**{**record, "role": UserRole(record["role"])})
    try:
        user = resolve_campus_user(
            db, profile,
            auto_create_students=settings.campus_sso_auto_create_students,
            auto_create_teachers=settings.campus_sso_auto_create_teachers,
            allow_unlisted_students=settings.campus_sso_allow_unlisted_students,
            blocked_student_numbers=frozenset(
                number.strip() for number in settings.campus_sso_blocked_student_numbers.split(",") if number.strip()
            ),
        )
    except CampusSsoError as exc:
        response = _page(f"<p>{escape(str(exc))}</p>", status_code=403)
    else:
        tag = campus_principal_tag(profile.school_id, profile.external_id)
        epoch = link.request_campus_epoch(request)
        switched = link.extract_campus_epoch_tag(epoch) != tag
        if switched:
            auth_service.revoke_presented_tokens(db, request, refresh_token)
            epoch = secrets.token_hex(16) + tag
        tokens = auth_service.issue_token_pair(
            user, **login_claims("campus", profile.external_id, campus_epoch=epoch),
            reuse_campus_db=None if switched else db,
            presented_tokens=None if switched else auth_service.presented_tokens(request, refresh_token),
        )
        claims = decode_token(tokens["access_token"])
        if not switched:
            auth_service.revoke_presented_tokens(db, request, refresh_token, keep_family=(user.id, claims["family_id"]))
        target = f"{_base()}/{'student' if user.role == UserRole.STUDENT else 'admin'}"
        nonce = secrets.token_urlsafe(24)
        generation = secrets.token_hex(16)
        boundary = (
            'const boundary = "studyagent-auth-boundary-seq";'
            'localStorage.setItem(boundary, String(Number(localStorage.getItem(boundary)) + 1));'
            'sessionStorage.removeItem("campus_learning_nav_stack");'
            'sessionStorage.removeItem("campus_learning_nav_owner");'
            'sessionStorage.removeItem("studyagent-nav-owner");'
            'sessionStorage.setItem("campus_learning_nav_boundary_seq", localStorage.getItem(boundary));'
            if switched else ""
        )
        response = _page(
            '<p>正在进入 StudyAgent…</p>'
            f'<script nonce="{nonce}">'
            'let sameFamily = false;'
            'try {'
            'const raw = localStorage.getItem("studyagent-access-token").split(".")[1];'
            'const old = JSON.parse(atob(raw.replace(/-/g, "+").replace(/_/g, "/")));'
            f'sameFamily = old.family_id === {json.dumps(claims["family_id"])}'
            f' && old.ceh === {json.dumps(claims["ceh"])};'
            '} catch (_) {}'
            f'localStorage.setItem("studyagent-access-token", {json.dumps(tokens["access_token"])});'
            f'localStorage.setItem("studyagent-refresh-token", {json.dumps(tokens["refresh_token"])});'
            f'{boundary}'
            'if (!sameFamily || !localStorage.getItem("studyagent-login-generation")) '
            f'localStorage.setItem("studyagent-login-generation", {json.dumps(generation)});'
            'localStorage.removeItem("studyagent-id-token-hint");'
            'localStorage.removeItem("studyagent-sso-session");'
            'localStorage.setItem("studyagent-campus-sso-session", "1");'
            f'location.replace({json.dumps(target)});</script>',
            nonce=nonce,
        )
        link.reset_browser(request, response, db, clear_epoch=False)
        secure = link.browser_is_secure(request)
        link.cookie(response, link.EPOCH, epoch, None, secure=secure)
        for name in ("studyagent_oidc_state", "studyagent_oidc_verifier"):
            response.delete_cookie(name, path="/", secure=secure, httponly=True, samesite="lax")
    response.delete_cookie(
        _COOKIE, path=_confirm_path(request), secure=link.browser_is_secure(request), httponly=True, samesite="lax",
    )
    return response
