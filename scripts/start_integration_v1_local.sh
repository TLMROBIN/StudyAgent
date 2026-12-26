#!/usr/bin/env bash
# Single-process Wave 4 harness. Keep generated state outside the checkout.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
py=/Users/binyu/Projects/StudyAgent/.venv/bin/python
export PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 ANONYMIZED_TELEMETRY=False
export APP_ENV=development PDF_PARSER_BACKEND=legacy CHAT_IMAGE_OCR_TIMEOUT_SECONDS=0
export EMBEDDING_BACKEND="${EMBEDDING_BACKEND:-hash}" CHROMADB_MODE=persistent
run="$(mktemp -d "${TMPDIR:-/tmp}/studyagent-wave4.XXXXXXXX")"
export TOPIC_DECISION_AUDIT_DIR="${TOPIC_DECISION_AUDIT_DIR:-$run/topic-decisions}"
mkdir -p "$run/redis"
export SQLITE_PATH="$run/synthetic.db" DATABASE_URL="sqlite:///$run/synthetic.db"
export CHROMADB_PATH="$run/chroma" UPLOAD_PATH="$run/uploads" DOCUMENT_BACKUP_PATH="$run/documents"
export TASK_ARTIFACT_PATH="$run/tasks" CHAT_ATTACHMENT_PATH="$run/chat" FEEDBACK_ATTACHMENT_PATH="$run/feedback"
export DATA_ENCRYPTION_KEY_FILE="$run/provider.key"
export BOOTSTRAP_ADMIN_PASSWORD="$("$py" -c 'import secrets;print(secrets.token_urlsafe(32))')"
export JWT_SECRET_KEY="$("$py" -c 'import secrets;print(secrets.token_urlsafe(32))')"
export REDIS_KEY_PREFIX="wave4-${run##*/}"
export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:19876/0}"
export WEB_BASE_PATH=/studyagent/
export INTEGRATION_PUBLIC_ORIGIN="${INTEGRATION_PUBLIC_ORIGIN:-http://127.0.0.1:18080}"
export INTEGRATION_SCHOOL_ID="${INTEGRATION_SCHOOL_ID:-demo}"
export INTEGRATION_HSP_BASE_URL="${INTEGRATION_HSP_BASE_URL:-http://127.0.0.1:18765}"
export INTEGRATION_EDUSIMU_BASE_URL="${INTEGRATION_EDUSIMU_BASE_URL:-http://127.0.0.1:18000}"
export INTEGRATION_HTTP_ORIGINS="$INTEGRATION_HSP_BASE_URL,$INTEGRATION_EDUSIMU_BASE_URL,http://127.0.0.1:18002"
export INTEGRATION_ALLOW_INTRANET_HTTP=1
export INTEGRATION_USER_KEYS="${INTEGRATION_USER_KEYS:-*}" INTEGRATION_ENABLED="${INTEGRATION_ENABLED:-1}"
export INTEGRATION_HANDOFF_ENABLED="${INTEGRATION_HANDOFF_ENABLED:-1}" INTEGRATION_RECEIPTS_ENABLED="${INTEGRATION_RECEIPTS_ENABLED:-1}"
export INTEGRATION_RECOMMENDATIONS_ENABLED="${INTEGRATION_RECOMMENDATIONS_ENABLED:-0}"
export INTEGRATION_CAMPUS_BRIDGE_ENABLED="${INTEGRATION_CAMPUS_BRIDGE_ENABLED:-0}"
export INTEGRATION_LOCAL_KEY="${INTEGRATION_LOCAL_KEY:-$("$py" -c 'import secrets;print(secrets.token_urlsafe(32))')}"
export CAMPUS_SSO_AUTO_CREATE_STUDENTS=false CAMPUS_SSO_AUTO_CREATE_TEACHERS=false CAMPUS_SSO_ALLOW_UNLISTED_STUDENTS=false
export CAMPUS_SSO_SCHOOL_ID="${CAMPUS_SSO_SCHOOL_ID:-school1}" CAMPUS_SSO_PROJECT_ID="${CAMPUS_SSO_PROJECT_ID:-studyagent}"
export CAMPUS_SSO_ALLOW_HTTP=true CAMPUS_SSO_TOKEN_URL="${CAMPUS_SSO_TOKEN_URL:-http://127.0.0.1:18088/getTokenInfo}"
export OIDC_ENABLED=true OIDC_CLIENT_ID=studyagent OIDC_CLIENT_SECRET=""
export OIDC_ISSUER="${OIDC_ISSUER:-http://127.0.0.1:18088/auth/realms/school-platform}"
export OIDC_REDIRECT_URI="$INTEGRATION_PUBLIC_ORIGIN/studyagent/api/auth/oidc/callback"
export LLM_PRIMARY_BASE_URL=http://127.0.0.1:18088/v1 LLM_FALLBACK_BASE_URL=http://127.0.0.1:18088/v1
export LLM_PRIMARY_API_KEY="" LLM_FALLBACK_API_KEY="" TOPIC_MODEL_MODE=off
"$py" - <<'PY'
import os
from urllib.parse import urlsplit
for k in ("REDIS_URL","INTEGRATION_PUBLIC_ORIGIN","INTEGRATION_HSP_BASE_URL","INTEGRATION_EDUSIMU_BASE_URL","OIDC_ISSUER","CAMPUS_SSO_TOKEN_URL"):
    u=urlsplit(os.environ[k])
    if u.hostname!="127.0.0.1" or u.username or u.password or not u.port:raise SystemExit(f"Loopback required for {k}")
from backend.database import Base,engine,SessionLocal
from backend.models.integration import migrate,execute
from backend.models.user import User,UserRole,CampusIdentity
Base.metadata.create_all(engine)
print(migrate(engine))
with SessionLocal.begin() as db:
    for i in (1,2):
        db.add(User(id=i,username=f"user{i}",full_name=f"合成学生{i}",role=UserRole.STUDENT,password_hash="!",grade=3))
        db.flush()
        db.add(CampusIdentity(school_id=os.environ["CAMPUS_SSO_SCHOOL_ID"],external_id=f"ext{i}",number=f"S00{i}",user_id=i))
        execute(db,"INSERT INTO integration_oidc_binding VALUES(:s,:iss,:sub,:id)",s=os.environ["INTEGRATION_SCHOOL_ID"],iss=os.environ["OIDC_ISSUER"],sub=f"s{i}",id=i)
PY
echo "Synthetic state: $run"
echo "Readiness: curl -fsS http://127.0.0.1:18002/health"
exec "$py" -m uvicorn backend.main:app --host 127.0.0.1 --port 18002 --no-proxy-headers --no-access-log
