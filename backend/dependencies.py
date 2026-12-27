from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from backend.database import db_pool_scope, get_db
from backend.models.user import User, UserRole
from backend.security import decode_token
from backend.services.auth_service import auth_service
from backend.services.integration_service import validate_browser_epoch
from backend.services.student_grade_service import student_grade_service

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/student/login")
DbSession = Annotated[Session, Depends(get_db)]


def get_current_user(db: DbSession, token: Annotated[str, Depends(oauth2_scheme)], request: Request) -> User:
    try:
        payload = decode_token(token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from exc

    if payload.get("type") != "access":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type")
    with db_pool_scope("request_auth"):
        user = auth_service.get_user_by_subject(db, payload.get("sub", ""))
    if user and payload.get("local_user_id", user.id) == user.id:
        validate_browser_epoch(request, db, user, payload)
    if auth_service.is_access_token_revoked(payload.get("jti", "")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token revoked")
    if user and not auth_service.is_active_session(db, user.id, payload):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session superseded by another login")
    if not user or not user.is_active or payload.get("local_user_id", user.id) != user.id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User unavailable")

    student_grade_service.ensure_user_grade_current(db, user)
    if auth_service.password_changed_after_token(user, payload):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired by password change")
    return user


def require_roles(*allowed_roles: UserRole):
    def dependency(current_user: Annotated[User, Depends(get_current_user)]) -> User:
        if current_user.role not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
        return current_user

    return dependency


CurrentUser = Annotated[User, Depends(get_current_user)]
CurrentStudent = Annotated[User, Depends(require_roles(UserRole.STUDENT))]
CurrentChatParticipant = Annotated[User, Depends(require_roles(UserRole.STUDENT, UserRole.TEACHER))]
CurrentTeacher = Annotated[User, Depends(require_roles(UserRole.TEACHER, UserRole.ADMIN))]
CurrentAdmin = Annotated[User, Depends(require_roles(UserRole.ADMIN))]
