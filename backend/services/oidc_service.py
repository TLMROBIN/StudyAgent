from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import urlencode

import httpx
from jose import jwt
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.models.user import User
from backend.services.auth_service import auth_service
from backend.services.integration_identity import login_claims, register_oidc_login


class OidcAuthError(ValueError):
    pass


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


class OidcService:
    def __init__(self) -> None:
        self.settings = get_settings()

    @property
    def authorization_endpoint(self) -> str:
        return f"{self.settings.oidc_issuer.rstrip('/')}/protocol/openid-connect/auth"

    @property
    def token_endpoint(self) -> str:
        return f"{self.settings.oidc_issuer.rstrip('/')}/protocol/openid-connect/token"

    @property
    def jwks_uri(self) -> str:
        return f"{self.settings.oidc_issuer.rstrip('/')}/protocol/openid-connect/certs"

    def create_login_state(self, *, change_password: bool = False, state=None, nonce=None, prompt=None) -> dict[str, str]:
        verifier = secrets.token_urlsafe(48)
        challenge = _base64url(hashlib.sha256(verifier.encode("ascii")).digest())
        state = state or secrets.token_urlsafe(32)
        nonce = nonce or secrets.token_urlsafe(32)
        params = {
            "response_type": "code",
            "client_id": self.settings.oidc_client_id,
            "redirect_uri": self.settings.oidc_redirect_uri,
            "scope": self.settings.oidc_scope,
            "nonce": nonce,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if prompt:
            params["prompt"] = prompt
        if change_password:
            params["kc_action"] = "UPDATE_PASSWORD"
        return {
            "state": state,
            "nonce": nonce,
            "code_verifier": verifier,
            "authorization_url": f"{self.authorization_endpoint}?{urlencode(params)}",
        }

    def exchange_code_for_claims(
        self,
        code: str,
        code_verifier: str,
        include_id_token_hint: bool = False,
        expected_nonce: str | None = None,
    ) -> dict | tuple[dict, str]:
        data = {
            "grant_type": "authorization_code",
            "client_id": self.settings.oidc_client_id,
            "code": code,
            "redirect_uri": self.settings.oidc_redirect_uri,
            "code_verifier": code_verifier,
        }
        if self.settings.oidc_client_secret:
            data["client_secret"] = self.settings.oidc_client_secret
        with httpx.Client(timeout=10, **({"trust_env": False} if expected_nonce is not None else {})) as client:
            token_response = client.post(self.token_endpoint, data=data)
            token_response.raise_for_status()
            token_payload = token_response.json()
            jwks_response = client.get(self.jwks_uri)
            jwks_response.raise_for_status()
            jwks = jwks_response.json()
        id_token = token_payload.get("id_token")
        if not id_token:
            raise OidcAuthError("OIDC token response did not include id_token")
        try:
            claims = jwt.decode(
                id_token,
                jwks,
                algorithms=["RS256"],
                options={"require_exp": True, "require_sub": True, "require_aud": True, "require_iss": True},
                audience=self.settings.oidc_client_id,
                issuer=self.settings.oidc_issuer.rstrip("/"),
                access_token=token_payload.get("access_token"),
            )
            aud = claims.get("aud")
            if expected_nonce is not None and (
                not expected_nonce or not isinstance(claims.get("sub"), str) or not claims["sub"]
                or not isinstance(claims.get("nonce"), str)
                or not secrets.compare_digest(expected_nonce.encode(), claims["nonce"].encode())
                or ("azp" in claims and claims["azp"] != self.settings.oidc_client_id)
                or (isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.settings.oidc_client_id)
            ):
                raise OidcAuthError("Invalid OIDC challenge")
            if include_id_token_hint:
                return claims, id_token
            return claims
        except Exception as exc:  # jose raises several concrete JWT errors.
            raise OidcAuthError("OIDC id_token validation failed") from exc

    def issue_local_tokens_for_claims(self, db: Session, claims: dict) -> dict[str, str | int | bool]:
        # 不再用邮箱前缀兜底：Keycloak 默认允许用户自行修改邮箱，改成 "admin@x" 即可冒绑他人账号
        username = claims.get("preferred_username")
        subject = claims.get("sub")
        if not username and not subject:
            raise OidcAuthError("OIDC claims did not include a usable username")

        filters = []
        if username:
            filters.append(User.username == username)
        if subject:
            filters.append(User.student_no == subject)
        users = db.scalars(select(User).where(or_(*filters))).all()
        if len(users) != 1 or not users[0].is_active or users[0].graduated_at:
            raise OidcAuthError("OIDC user is not bound to an active StudyAgent account")

        user = users[0]
        tokens = auth_service.issue_token_pair(user, **login_claims("oidc", subject))
        tokens["role"] = user.role.value
        register_oidc_login(db, user, claims)
        return tokens


oidc_service = OidcService()
