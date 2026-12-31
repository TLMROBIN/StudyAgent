"""Create or refresh two local test accounts (admin + student) and issue login tokens.

Why this script exists
----------------------
Local password login endpoints (`/api/auth/staff/login`, `/api/auth/student/login`)
are hard-disabled in this codebase (403; commit 578ffc1). Accounts are normally
provisioned through OIDC/Keycloak. On a LAN dev box without Keycloak, the only
safe way to use a test account is:

1. Create/refresh the User rows here (idempotent).
2. Issue a real token pair via `auth_service.issue_token_pair` — the same code
   path the OIDC callback uses (`login_claims("oidc", sub)`).
3. Paste the access token into the browser's localStorage, then open the app.

Accounts
--------
  admin   / TestAdmin-2026!    (role=admin, 全部管理端页面)
  student / TestStudent-2026!  (role=student, 高二1班)

These passwords work on the login page ONLY where LOCAL_PASSWORD_LOGIN_ENABLED=1
(host_dev.sh backend). Elsewhere the /api/auth/local/login endpoint stays 403.

Usage (backend container — recommended, deps already installed)
----------------------------------------------------------
  docker compose -f docker-compose.yml -f docker-compose.local.yml exec backend \
      python scripts/ensure_test_accounts.py

Then in the browser (前端 8098 端口):
  localStorage.setItem('studyagent-access-token',  '<打印出的 access_token>');
  localStorage.setItem('studyagent-refresh-token', '<打印出的 refresh_token>');
  localStorage.setItem('studyagent-login-generation', 'manual');
  location.href = '/student';   // or '/admin'

Notes
-----
* Tokens expire: access 30min (see ACCESS_TOKEN_EXPIRE_MINUTES), refresh 7 days.
  Re-run this script to reissue; each run revokes the previous token family.
* must_change_password is left False: `/api/auth/change-password` is disabled and
  `integration_identity.student()` blocks chat when the flag is set without an
  integration channel.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select

from backend.database import Base, SessionLocal
from backend.models.user import Classroom, User, UserRole
from backend.security import get_password_hash
from backend.services.auth_service import auth_service
from backend.services.integration_identity import login_claims

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "TestAdmin-2026!"      # 仅记录用途：本地密码登录已禁用
ADMIN_NAME = "本地测试管理员"

STUDENT_USERNAME = "student"
STUDENT_PASSWORD = "TestStudent-2026!"  # 仅记录用途：本地密码登录已禁用
STUDENT_NAME = "本地测试学生"
STUDENT_NO = "20990001"
CLASSROOM_GRADE = 2
CLASSROOM_NAME = "1班"


def ensure_classroom(db) -> Classroom:
    classroom = db.scalar(
        select(Classroom).where(Classroom.grade == CLASSROOM_GRADE, Classroom.name == CLASSROOM_NAME)
    )
    if classroom:
        return classroom
    classroom = Classroom(grade=CLASSROOM_GRADE, name=CLASSROOM_NAME)
    db.add(classroom)
    db.commit()
    db.refresh(classroom)
    return classroom


def ensure_account(db, *, username: str, full_name: str, role: UserRole, student_no: str | None,
                   grade: int | None, classroom_id: int | None, password: str | None = None) -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user:
        user.full_name = full_name
        user.role = role
        user.is_active = True
        user.must_change_password = False
        user.failed_login_count = 0
        user.locked_until = None
        # 写入真实哈希：仅本机 LOCAL_PASSWORD_LOGIN_ENABLED=1 时可登录（远端开关关闭，不影响生产）
        if password and (not user.password_hash or user.password_hash == "sso-managed"):
            user.password_hash = get_password_hash(password)
        if student_no:
            user.student_no = student_no
        if grade is not None:
            user.grade = grade
        if classroom_id is not None:
            user.classroom_id = classroom_id
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    user = User(
        username=username,
        student_no=student_no,
        full_name=full_name,
        role=role,
        # 真实哈希：仅本机临时登录开关开启时可密码登录；远端 LOCAL_PASSWORD_LOGIN_ENABLED
        # 默认关闭，/api/auth/local/login 返回 403，行为与历史版本一致
        password_hash=get_password_hash(password) if password else "sso-managed",
        grade=grade,
        classroom_id=classroom_id,
        must_change_password=False,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def main() -> None:
    db = SessionLocal()
    try:
        # 幂等建表：允许在 compose 首次启动前执行（main.py lifespan 里也会 create_all，两边等价）
        Base.metadata.create_all(bind=db.get_bind())
        classroom = ensure_classroom(db)
        admin = ensure_account(
            db, username=ADMIN_USERNAME, full_name=ADMIN_NAME, role=UserRole.ADMIN,
            student_no=None, grade=None, classroom_id=None, password=ADMIN_PASSWORD,
        )
        student = ensure_account(
            db, username=STUDENT_USERNAME, full_name=STUDENT_NAME, role=UserRole.STUDENT,
            student_no=STUDENT_NO, grade=CLASSROOM_GRADE, classroom_id=classroom.id, password=STUDENT_PASSWORD,
        )

        results = {}
        for label, user in (("admin", admin), ("student", student)):
            # 与 OIDC callback 相同的签发通道；每次运行都会吊销上一个 token family
            tokens = auth_service.issue_token_pair(user, **login_claims("oidc", user.student_no or user.username))
            results[label] = {
                "username": user.username,
                "role": user.role.value,
                "user_id": user.id,
                "recorded_password": ADMIN_PASSWORD if label == "admin" else STUDENT_PASSWORD,
                "access_token": tokens["access_token"],
                "refresh_token": tokens["refresh_token"],
                "access_expires_in_seconds": tokens["expires_in_seconds"],
            }

        print(json.dumps(results, ensure_ascii=False, indent=2))
        print(
            "\n浏览器使用（前端 http://127.0.0.1:8098）：\n"
            "  1. 打开 DevTools → Console\n"
            "  2. localStorage.setItem('studyagent-access-token', '<上面 admin 或 student 的 access_token>');\n"
            "     localStorage.setItem('studyagent-refresh-token', '<对应 refresh_token>');\n"
            "     localStorage.setItem('studyagent-login-generation', 'manual');\n"
            "  3. location.href = '/student'  （学生端）或 '/admin'（管理端）\n"
            "令牌过期后重跑本脚本换新（旧 family 自动吊销）。",
            file=sys.stderr,
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
