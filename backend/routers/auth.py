from datetime import UTC, datetime
import httpx
from backend.services import integration_service as link
from backend.services.integration_identity import login_claims
from backend.services.integration_protocol import Fault, opaque, require, validate
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from backend.dependencies import CurrentUser, DbSession, oauth2_scheme
from backend.models.schemas import (
    LocalLoginResponse,
    LogoutRequest,
    PasswordChangeRequest,
    RefreshTokenRequest,
    StaffLoginRequest,
    StudentLoginRequest,
    TokenResponse,
    UserNoticeAcceptRequest,
    UserRead,
)
from backend.security import decode_token
from backend.services.audit_service import audit_service
from backend.services.auth_service import auth_service
from backend.services.oidc_service import OidcAuthError, oidc_service
from backend.config import get_settings
from backend.user_notice import CURRENT_USER_NOTICE_VERSION

router = APIRouter(prefix="/api/auth", tags=["auth"])
OIDC_DISABLED_MESSAGE = "统一平台登录暂未启用，请联系管理员。"
PASSWORD_LOGIN_DISABLED_MESSAGE = "本系统已切换为统一认证登录，请通过统一平台入口登录"


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _ensure_oidc_enabled() -> None:
    if not get_settings().oidc_enabled:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=OIDC_DISABLED_MESSAGE)


@router.post("/student/login")
def student_login(payload: StudentLoginRequest, request: Request, db: DbSession) -> None:
    # 本地账号密码登录已停用，仅保留统一认证（OIDC）登录入口
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=PASSWORD_LOGIN_DISABLED_MESSAGE)


@router.post("/staff/login")
def staff_login(payload: StaffLoginRequest, request: Request, db: DbSession) -> None:
    # 本地账号密码登录已停用，仅保留统一认证（OIDC）登录入口
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=PASSWORD_LOGIN_DISABLED_MESSAGE)


@router.post("/local/login", response_model=LocalLoginResponse)
def local_login(payload: StaffLoginRequest, request: Request, db: DbSession) -> TokenResponse:
    """本机临时登录（无 Keycloak 时用）：由 LOCAL_PASSWORD_LOGIN_ENABLED 显式开启。

    不复用/不改动 /student/login 与 /staff/login 的停用语义；生产环境开关默认关闭，
    本端点同样返回 403，行为与历史版本一致。密码校验复用 auth_service 的
    bcrypt 校验 + 10 次/分钟限速 + 5 次锁定 15 分钟逻辑。
    """
    if not get_settings().local_password_login_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=PASSWORD_LOGIN_DISABLED_MESSAGE)
    user = auth_service.authenticate_staff(db, payload.username, payload.password, _client_ip(request))
    if user is None:
        # 学生账号走学生校验通道（角色与学号约束一致），失败信息不区分账号存在性
        user = auth_service.authenticate_student(db, payload.username, payload.password, _client_ip(request))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    tokens = auth_service.issue_token_pair(user, **login_claims("oidc", user.student_no or user.username))
    audit_service.log(
        db,
        actor=user,
        action="local_login",
        target_type="user",
        target_id=str(user.id),
        result="success",
        ip_address=_client_ip(request),
        detail={"username": user.username, "role": user.role.value},
    )
    return LocalLoginResponse(**tokens, role=user.role.value)


@router.get("/oidc/config")
def oidc_config() -> dict[str, bool | str]:
    return {
        "enabled": get_settings().oidc_enabled,
        "local_login_enabled": get_settings().local_password_login_enabled,
        "message": "" if get_settings().oidc_enabled else OIDC_DISABLED_MESSAGE,
    }


@router.get("/oidc/login")
def oidc_login(request: Request = None, db: DbSession = None, resume: str = "", interactive: str = "") -> RedirectResponse:
    _ensure_oidc_enabled()
    if not resume:
        require(not interactive and (request is None or not request.query_params), "state_invalid")
        return _oidc_redirect()
    require(set(request.query_params) <= {"resume","interactive"}, "state_invalid")
    require(interactive in ("","1") and all(len(request.query_params.getlist(k)) == 1 for k in request.query_params), "state_invalid")
    state = opaque()
    _, flow = link.flow_auth(db, request, resume=resume, interactive=bool(interactive), new_state=state)
    return _oidc_redirect(state=state, nonce=flow["nonce"], prompt="login" if interactive else "none", resume=resume)


@router.get("/oidc/change-password")
def oidc_change_password() -> RedirectResponse:
    raise HTTPException(status_code=410, detail="子系统改密已停用，请返回统一目录页修改统一密码")


def _oidc_redirect(*, change_password: bool = False, resume="", **options) -> RedirectResponse:
    _ensure_oidc_enabled()
    login_state = oidc_service.create_login_state(change_password=True) if change_password else oidc_service.create_login_state(**options)
    response = RedirectResponse(login_state["authorization_url"], status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        "studyagent_oidc_state",
        login_state["state"],
        httponly=True,
        samesite="lax",
        secure=get_settings().oidc_redirect_uri.startswith("https://"),
        max_age=300 if resume else 600,
        path="/",
    )
    response.set_cookie(
        "studyagent_oidc_verifier",
        ".".join([login_state["code_verifier"],login_state["nonce"],resume]),
        httponly=True,
        samesite="lax",
        secure=get_settings().oidc_redirect_uri.startswith("https://"),
        max_age=300 if resume else 600,
        path="/",
    )
    return response


@router.get("/oidc/callback", response_class=HTMLResponse)
def oidc_callback(code: str = "", state: str = "", request: Request = None, db: DbSession = None, error: str = "") -> Response:
    _ensure_oidc_enabled()
    expected_state = request.cookies.get("studyagent_oidc_state")
    code_verifier = request.cookies.get("studyagent_oidc_verifier")
    if not expected_state or not code_verifier or not secrets.compare_digest(expected_state, state):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid OIDC state")
    verifier, _, challenge = code_verifier.partition(".")
    nonce, _, resume = challenge.partition(".")
    if len(request.headers.getlist("cookie")) > 1 or any(request.headers.get("cookie","").count(k+"=") != 1 for k in ("studyagent_oidc_state","studyagent_oidc_verifier")):
        raise Fault("state_invalid")
    if request.scope.get("query_string") and (
        set(request.query_params) - {"code","state","error","error_description","error_uri","session_state","iss"}
        or any(len(request.query_params.getlist(k))>1 for k in request.query_params)
        or ("iss" in request.query_params and request.query_params["iss"] != get_settings().oidc_issuer)
    ):
        raise Fault("state_invalid")
    row, flow = link.flow_auth(db, request, state=state) if resume else (None,None)
    if flow:
        if nonce != flow["nonce"] or link.sha(resume) != row["resume_hash"]:
            link.terminate_flow(db, row)
            raise Fault("state_invalid")
    if error or not code:
        if flow and not code and error in {"interaction_required","login_required"} and not row["interactive_used"]:
            validate("Opaque", resume)
            return HTMLResponse(f'<meta charset="utf-8"><a style="display:inline-block;padding:16px" href="/studyagent/api/auth/oidc/login?resume={resume}&amp;interactive=1">确认本人身份继续</a><a style="display:inline-block;padding:16px" href="/studyagent/">安全返回</a>', headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
        link.terminate_flow(db, row)
        raise Fault("state_invalid")
    restored = None
    try:
        claims, id_token_hint = oidc_service.exchange_code_for_claims(
            code,
            verifier,
            expected_nonce=nonce,
            include_id_token_hint=True,
        )
        if flow:
            user, restored = link.finish_flow(db, row, flow, claims)
            tokens = auth_service.issue_token_pair(user, **login_claims("oidc", claims["sub"]))
        else:
            tokens = oidc_service.issue_local_tokens_for_claims(db, claims)
    except Fault:
        link.terminate_flow(db, row)
        raise
    except (OidcAuthError,httpx.HTTPError,ValueError):
        link.terminate_flow(db, row)
        raise HTTPException(status_code=401, detail="统一认证失败，请重新登录") from None

    web_base = get_settings().web_base_path.rstrip("/") + "/"
    # Keycloak owns password policy for OIDC users. A legacy local-password
    # flag must not send an authenticated user back to the SSO-only login page.
    target = restored or f"{web_base}{'student' if tokens.get('role') == 'student' else 'admin'}"
    html = f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>统一认证登录中</title></head>
<body>
<p>统一认证成功，正在进入 StudyAgent...</p>
<script>
localStorage.setItem("studyagent-access-token", {tokens["access_token"]!r});
localStorage.setItem("studyagent-refresh-token", {tokens["refresh_token"]!r});
localStorage.setItem("studyagent-id-token-hint", {id_token_hint!r});
localStorage.setItem("studyagent-login-generation", String(Date.now()));
localStorage.setItem("studyagent-sso-session", "1");
localStorage.removeItem("studyagent-campus-sso-session");
location.replace({target!r});
</script>
</body>
</html>"""
    response = HTMLResponse(html, headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
    link.reset_browser(request, response, db)
    response.delete_cookie("studyagent_oidc_state", path="/")
    response.delete_cookie("studyagent_oidc_verifier", path="/")
    return response


@router.post("/refresh", response_model=TokenResponse)
def refresh_token(payload: RefreshTokenRequest, db: DbSession) -> TokenResponse:
    try:
        decoded = decode_token(payload.refresh_token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token") from exc

    user, tokens = auth_service.rotate_refresh_token(db, decoded)
    if not user or not tokens:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token expired")
    return TokenResponse(**tokens)


@router.post("/logout")
def logout(
    payload: LogoutRequest,
    request: Request,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    access_token: Annotated[str, Depends(oauth2_scheme)],
) -> dict[str, str]:
    try:
        refresh_payload = decode_token(payload.refresh_token)
        access_payload = decode_token(access_token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from exc

    family_id = refresh_payload.get("family_id")
    if family_id:
        auth_service.revoke_family(current_user.id, family_id)

    access_jti = access_payload.get("jti")
    access_exp = int(access_payload.get("exp", 0))
    ttl_seconds = max(access_exp - int(datetime.now(UTC).timestamp()), 1)
    if access_jti:
        auth_service.revoke_access_token(access_jti, ttl_seconds=ttl_seconds)

    link.reset_browser(request, response, db, logout=True)
    return {"status": "ok"}


@router.get("/me", response_model=UserRead)
def read_me(current_user: CurrentUser) -> UserRead:
    return UserRead.model_validate(current_user)


@router.post("/user-notice/accept", response_model=UserRead)
def accept_user_notice(
    payload: UserNoticeAcceptRequest,
    request: Request,
    db: DbSession,
    current_user: CurrentUser,
) -> UserRead:
    if payload.version.strip() != CURRENT_USER_NOTICE_VERSION:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户须知版本已更新，请刷新页面重新阅读并确认",
        )
    current_user.user_notice_accepted_version = CURRENT_USER_NOTICE_VERSION
    current_user.user_notice_accepted_at = datetime.now(UTC)
    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    audit_service.log(
        db,
        actor=current_user,
        action="user_notice_accepted",
        target_type="user",
        target_id=str(current_user.id),
        result="success",
        ip_address=_client_ip(request),
        detail={"version": CURRENT_USER_NOTICE_VERSION},
    )
    return UserRead.model_validate(current_user)


@router.post("/change-password", response_model=UserRead)
def change_password(payload: PasswordChangeRequest, db: DbSession, current_user: CurrentUser) -> UserRead:
    raise HTTPException(status_code=409, detail="本地密码已停用，请在统一目录页管理统一密码")
