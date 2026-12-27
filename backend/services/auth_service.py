from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import time
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.models.integration import one
from backend.models.user import User, UserRole
from backend.security import create_access_token, create_refresh_token, decode_token, get_password_hash, verify_password
from backend.services.student_grade_service import student_grade_service
from backend.services.store_service import store


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class AuthService:
    def __init__(self) -> None:
        self.settings = get_settings()

    def seed_bootstrap_admin(self, db: Session) -> User:
        admin = db.scalar(select(User).where(User.role == UserRole.ADMIN).limit(1))
        if admin:
            return admin

        admin = User(
            username=self.settings.bootstrap_admin_username,
            full_name="系统管理员",
            role=UserRole.ADMIN,
            password_hash="sso-managed",
            must_change_password=False,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)
        return admin

    def get_user_by_subject(self, db: Session, subject: str) -> User | None:
        return db.scalar(select(User).where(User.username == subject).limit(1))

    def authenticate_student(self, db: Session, username: str, password: str, client_ip: str | None = None) -> User | None:
        user = db.scalar(select(User).where(User.username == username).limit(1))
        if user and user.role != UserRole.STUDENT:
            return None
        return self._authenticate(db, user, password, client_ip)

    def authenticate_staff(self, db: Session, username: str, password: str, client_ip: str | None = None) -> User | None:
        user = db.scalar(select(User).where(User.username == username).limit(1))
        if user and user.role == UserRole.STUDENT:
            return None
        return self._authenticate(db, user, password, client_ip)

    def _authenticate(self, db: Session, user: User | None, password: str, client_ip: str | None = None) -> User | None:
        if not user or not user.is_active:
            return None
        if user.locked_until and _as_utc(user.locked_until) > datetime.now(UTC):
            return None
        attempt_key = f"login:{user.id}:{client_ip or 'unknown'}"
        attempts = int(store.get(attempt_key) or "0")
        if attempts >= 10:
            return None

        if not verify_password(password, user.password_hash):
            user.failed_login_count += 1
            store.set(attempt_key, str(attempts + 1), ttl_seconds=60)
            if user.failed_login_count >= 5:
                user.locked_until = datetime.now(UTC) + timedelta(minutes=15)
            db.add(user)
            db.commit()
            return None

        user.failed_login_count = 0
        user.locked_until = None
        db.add(user)
        db.commit()
        student_grade_service.ensure_user_grade_current(db, user)
        return user

    def issue_token_pair(
        self, user: User, *, family_id: str | None = None, integration_auth=None,
        integration_sub=None, integration_authority=None, auth_source=None, ceh=None,
        prepare_delivery: Callable[[str], int] | None = None,
        reuse_campus_db: Session | None = None, presented_tokens: set[str] | None = None,
    ) -> dict[str, str | int | bool]:
        current = self._current_family_key(user.id)
        previous = store.get(current)
        bindings = {"local_user_id": user.id}
        if integration_auth in ("oidc", "campus"):
            bindings.update(integration_auth=integration_auth, integration_sub=integration_sub, integration_authority=integration_authority)
        if ceh is not None:
            bindings.update(auth_source=auth_source, ceh=ceh)
        if prepare_delivery:
            bindings["handoff_delivery"] = True
        if reuse_campus_db is not None and ceh and previous and not prepare_delivery:
            retained = self._reissue_campus_pair(reuse_campus_db, user, previous, bindings, presented_tokens or ())
            if retained:
                return retained
        family_id = family_id or str(uuid4())
        access_token, access_jti = create_access_token(user.username, user.role.value, family_id, bindings=bindings)
        refresh_token, refresh_jti = create_refresh_token(user.username, user.role.value, family_id, bindings=bindings)

        refresh_ttl = self.refresh_ttl
        refresh = self._refresh_key(user.id, family_id)
        access = self._access_subject_key(access_jti)
        members = self._user_families_key(user.id)
        due_ms = prepare_delivery(access_jti) if prepare_delivery else None
        try:
            # Only the final CAS makes these staged records current. A login
            # completed during staging wins over this stale publisher.
            store.set(refresh, self._refresh_record(refresh_jti, bindings), ttl_seconds=refresh_ttl)
            if not prepare_delivery:
                store.sadd(members, family_id)
            elif not due_ms or int(time() * 1000) >= due_ms or not store.stage_delivery_member(members, family_id, due_ms):
                raise RuntimeError("Handoff reservation expired or revoked")
            store.set(access, user.username, ttl_seconds=self.settings.access_token_expire_minutes * 60)
            if not store.publish_family(
                current, members, refresh, access, self._refresh_key(user.id, previous or ""),
                previous, family_id, refresh_ttl, due_ms,
            ):
                raise RuntimeError("Login superseded or incomplete")
        except Exception:
            if not prepare_delivery:  # Handoffs have their own durable compensation.
                self.revoke_family(user.id, family_id, access_jti=access_jti)
            raise

        return self._pair_result(user, access_token, refresh_token)

    def _reissue_campus_pair(self, db: Session, user: User, family: str, bindings: dict, presented_tokens):
        key = self._refresh_key(user.id, family)
        record = store.get(key)
        if not record:
            return None
        jti, _, scope = record.partition(":")
        ceh, _, delivery = scope.partition(":")
        presented_refresh = None
        if not scope:
            # The previous release stored only the JTI. A signed current refresh can bind that record.
            for token in presented_tokens:
                try:
                    claims = decode_token(token)
                except ValueError:
                    continue
                if (claims.get("type") == "refresh" and claims.get("local_user_id") == user.id
                        and claims.get("sub") == user.username and claims.get("family_id") == family
                        and claims.get("jti") == jti and claims.get("ceh") == bindings["ceh"]
                        and not self.password_changed_after_token(user, claims)):
                    ceh, delivery = claims["ceh"], "1" if claims.get("handoff_delivery") else "0"
                    presented_refresh = token
                    break
        if ceh != bindings["ceh"]:
            return None
        if delivery == "1":
            bindings = {**bindings, "handoff_delivery": True}
        if not self.is_active_session(db, user.id, dict(bindings, family_id=family)):
            return None
        access_token, access_jti = create_access_token(user.username, user.role.value, family, bindings=bindings)
        renewal = presented_refresh or create_refresh_token(
            user.username, user.role.value, family, bindings=bindings, jti=jti,
        )[0]
        access = self._access_subject_key(access_jti)
        store.set(access, user.username, ttl_seconds=self.settings.access_token_expire_minutes * 60)
        if not store.retain_family(self._current_family_key(user.id), key, family, record,
                                   self._refresh_record(jti, bindings)):
            store.delete(access)
            raise RuntimeError("Campus session changed during confirmation")
        return self._pair_result(user, access_token, renewal)

    @staticmethod
    def _refresh_record(jti: str, bindings: dict) -> str:
        ceh = bindings.get("ceh")
        return f"{jti}:{ceh}:{int(bool(bindings.get('handoff_delivery')))}" if ceh else jti

    def _pair_result(self, user: User, access_token: str, refresh_token: str) -> dict[str, str | int | bool]:
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in_seconds": self.settings.access_token_expire_minutes * 60,
            "must_change_password": user.must_change_password,
        }

    def rotate_refresh_token(self, db: Session, refresh_payload: dict, *, request=None) -> tuple[User | None, dict[str, str | int | bool] | None]:
        if refresh_payload.get("type") != "refresh":
            return None, None

        user = self.get_user_by_subject(db, refresh_payload.get("sub", ""))
        if not user or refresh_payload.get("local_user_id", user.id) != user.id:
            return None, None
        if request is not None:
            from backend.services.integration_service import validate_browser_epoch
            validate_browser_epoch(request, db, user, refresh_payload)
        student_grade_service.ensure_user_grade_current(db, user)

        family_id = refresh_payload.get("family_id", "")
        presented_jti = refresh_payload.get("jti", "")
        if not self.is_active_session(db, user.id, refresh_payload):
            return None, None
        record = store.get(self._refresh_key(user.id, family_id))
        if not record:
            return None, None
        current_jti, _, scope = record.partition(":")
        if current_jti != presented_jti or (scope and record != self._refresh_record(presented_jti, refresh_payload)):
            self.revoke_family(user.id, family_id)
            return None, None

        if not user.is_active or self.password_changed_after_token(user, refresh_payload):
            return None, None
        from backend.services.integration_identity import refresh_claims
        from backend.services.integration_protocol import Fault
        try:
            bindings = refresh_claims(db, user, refresh_payload)
        except Fault:
            self.revoke_family(user.id, family_id)
            return None, None
        next_access_token, next_access_jti = create_access_token(user.username, user.role.value, family_id, bindings=bindings)
        next_refresh_token, next_refresh_jti = create_refresh_token(user.username, user.role.value, family_id, bindings=bindings)
        refresh_ttl = self.refresh_ttl
        store.set(self._refresh_key(user.id, family_id), self._refresh_record(next_refresh_jti, bindings), ttl_seconds=refresh_ttl)
        store.set(self._access_subject_key(next_access_jti), user.username, ttl_seconds=self.settings.access_token_expire_minutes * 60)
        return user, self._pair_result(user, next_access_token, next_refresh_token)

    @property
    def refresh_ttl(self) -> int:
        return self.settings.refresh_token_expire_days * 24 * 60 * 60

    def revoke_delivery(self, user_id: int, family: str, access_jti: str) -> None:
        store.revoke_delivery(
            self._current_family_key(user_id), self._user_families_key(user_id),
            self._refresh_key(user_id, family), self._access_subject_key(access_jti),
            family, self.refresh_ttl,
        )

    def revoke_family(self, user_id: int, family_id: str, *, access_jti: str | None = None) -> None:
        store.delete_if_equal(self._current_family_key(user_id), family_id)
        store.delete(self._refresh_key(user_id, family_id))
        store.srem(self._user_families_key(user_id), family_id)
        if access_jti:
            store.delete(self._access_subject_key(access_jti))

    @staticmethod
    def presented_tokens(request, refresh_token: str = "") -> set[str]:
        tokens = {refresh_token}
        for header in request.headers.getlist("authorization"):
            scheme, _, bearer = header.partition(" ")
            if scheme.lower() == "bearer":
                tokens.add(bearer)
        tokens.update(request.headers.getlist("x-refresh-token"))
        tokens.update(request.headers.getlist("refresh-token"))
        for key in ("refresh_token", "studyagent_refresh_token", "studyagent-refresh-token"):
            if value := request.cookies.get(key):
                tokens.add(value)
        return tokens - {""}

    def revoke_presented_tokens(self, db: Session, request, refresh_token: str = "", *, keep_family=None) -> bool:
        valid = True
        for token in self.presented_tokens(request, refresh_token):
            try:
                claims = decode_token(token, verify_exp=False)
            except ValueError:
                valid = False
                continue
            user = self.get_user_by_subject(db, claims.get("sub", ""))
            if not user or claims.get("local_user_id", user.id) != user.id:
                valid = False
                continue
            if (user.id, claims.get("family_id")) == keep_family:
                continue
            if claims.get("family_id"):
                self.revoke_family(user.id, claims["family_id"])
            if claims.get("type") == "access" and claims.get("jti"):
                ttl = claims["exp"] - int(time())
                if ttl > 0:
                    self.revoke_access_token(claims["jti"], ttl)
        return valid

    def revoke_all_families(self, user_id: int) -> None:
        for family_id in store.smembers(self._user_families_key(user_id)):
            store.delete(self._refresh_key(user_id, family_id))
        store.delete_set(self._user_families_key(user_id))
        store.delete(self._current_family_key(user_id))

    def is_current_family(self, user_id: int, family_id: str) -> bool:
        return bool(family_id) and store.get(self._current_family_key(user_id)) == family_id

    @staticmethod
    def family_store_scope() -> str:
        # A process running in memory fallback must never acknowledge a Redis cleanup.
        return f"{store.backend_name}:{getattr(store, 'prefix', '')}"

    def is_active_session(self, db: Session, user_id: int, payload: dict) -> bool:
        family = payload.get("family_id", "")
        if "handoff_delivery" not in payload:
            return self.is_current_family(user_id, family)
        # Absence (including a swept or lost row) is never proof of delivery.
        try:
            return bool(
                payload["handoff_delivery"] is True
                and one(
                    db, """SELECT 1 FROM integration_family_cleanup
                    WHERE family_id=:f AND user_id=:u AND store_scope=:scope AND state='confirmed'""",
                    f=family, u=user_id, scope=self.family_store_scope(),
                )
                and store.get(store.delivery_tombstone(family)) is None
                and self.is_current_family(user_id, family)
            )
        except Exception:
            # Neither a store outage nor an unavailable database authorizes a token.
            return False

    def revoke_access_token(self, access_jti: str, ttl_seconds: int) -> None:
        store.set(self._blacklist_key(access_jti), "1", ttl_seconds=ttl_seconds)

    def is_access_token_revoked(self, access_jti: str) -> bool:
        return store.get(self._blacklist_key(access_jti)) == "1"

    def password_changed_after_token(self, user: User, payload: dict) -> bool:
        issued_at = payload.get("iat")
        if not issued_at:
            return False
        return int(user.password_changed_at.timestamp()) > int(issued_at)

    def update_password(self, db: Session, user: User, new_password: str) -> User:
        user.password_hash = get_password_hash(new_password)
        user.must_change_password = False
        user.failed_login_count = 0
        user.locked_until = None
        user.password_changed_at = datetime.now(UTC)
        db.add(user)
        db.commit()
        db.refresh(user)
        self.revoke_all_families(user.id)
        return user

    @staticmethod
    def _current_family_key(user_id: int) -> str:
        return f"current_family:{user_id}"

    @staticmethod
    def _refresh_key(user_id: int, family_id: str) -> str:
        return f"refresh:{user_id}:{family_id}"

    @staticmethod
    def _user_families_key(user_id: int) -> str:
        return f"user_families:{user_id}"

    @staticmethod
    def _blacklist_key(access_jti: str) -> str:
        return f"blacklist:{access_jti}"

    @staticmethod
    def _access_subject_key(access_jti: str) -> str:
        return f"access_subject:{access_jti}"


auth_service = AuthService()
