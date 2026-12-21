"""Loopback acceptance server for the two-model student and model management screens."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from fastapi import Request
from sqlalchemy import select

sandbox = TemporaryDirectory(prefix="studyagent-assignments-")
os.environ.update(
    DATABASE_URL=f"sqlite:///{sandbox.name}/app.db",
    SQLITE_PATH=f"{sandbox.name}/app.db",
    CHROMADB_MODE="persistent",
    CHROMADB_PATH=f"{sandbox.name}/chroma",
    CHAT_ATTACHMENT_PATH=f"{sandbox.name}/attachments",
    REDIS_URL="redis://127.0.0.1:1/0",
    ANONYMIZED_TELEMETRY="False",
)

sys.path.insert(0, str(Path("tests").resolve()))
from test_chat_model_assignments import GLM, TARGET, VISION, seed_models, _create_admin
from test_chat_stream import _build_chat_test_client, _build_session_factory, _create_student

from backend.dependencies import get_current_user
from backend.models.llm_model import LLMModelConfig
from backend.models.llm_usage import LLMUsageEvent
from backend.models.system_config import SystemConfig
from backend.routers import chat, llm_provider, llm_usage
from backend.services.chat_routing_service import CHAT_ROUTING_KEY
from backend.services.rag_service import RetrievalResult
from backend.services.store_service import MemoryStore

factory = _build_session_factory()
student, admin = _create_student(factory), _create_admin(factory)
seed_models(factory)
with factory() as db:
    db.add(SystemConfig(key=CHAT_ROUTING_KEY, value=TARGET.model_dump_json()))
    historical = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == GLM))
    db.add(LLMUsageEvent(
        user_id=student.id, model_config_id=historical.id, provider_account_id=historical.provider_account_id,
        model_key=GLM, provider_name="302ai", provider_model=historical.provider_model,
        billing_mode="request_count", request_count=1,
    ))
    db.commit()

app = _build_chat_test_client(factory, student).app
app.include_router(llm_provider.router)
app.include_router(llm_usage.router)
calls = []


def identity(request: Request):
    return admin if request.headers.get("authorization") == "Bearer synthetic-admin" else student


app.dependency_overrides[get_current_user] = identity
chat.llm_service._session_factory = factory
chat.chat_attachment_service.base_dir = Path(sandbox.name) / "attachments"
chat.llm_quota_service.store = MemoryStore()
chat.request_replay_service.store_backend = MemoryStore()
chat.question_cache_service.is_cacheable = lambda **kwargs: False
chat.rag_service.retrieve = lambda *args, **kwargs: RetrievalResult(context="", chunks=[])


async def academic(**kwargs):
    return "academic"


async def no_suggestions(**kwargs):
    return []


chat.intent_classify_service.classify_topic = academic
chat.suggested_reply_service.generate = no_suggestions


def upstream(request):
    body = json.loads(request.content)
    calls.append({key: body[key] for key in ("model", "stream", "enable_thinking", "reasoning_effort") if key in body})
    if body["model"] in VISION:
        image_summary = {
            "is_academic": True,
            "subject_guess": "物理",
            "question_text": "图中物块受拉力与摩擦力，如何确定合力方向？",
            "known_conditions": ["物块受水平拉力和摩擦力"],
            "printed_answer": "参考答案 C",
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(image_summary)}}]})
    if body["model"] == "qwen/qwen3.7-plus/v2" and "斜面上的合力方向如何判断" in json.dumps(body, ensure_ascii=False):
        return httpx.Response(429)
    frames = [
        {"choices": [{"delta": {"reasoning_content": "private-chain-sentinel"}}]},
        {"choices": [{"delta": {"content": "你能先说说研究对象受到了哪些力吗？"}}]},
        {"choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}},
    ]
    return httpx.Response(200, text="".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n")


chat.llm_service._chat_http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
chat.llm_service._vision_http_client = chat.llm_service._chat_http_client


@app.get("/api/auth/me")
def profile(request: Request):
    user = identity(request)
    return {"id": user.id, "username": user.username, "full_name": "合成用户", "role": user.role.value,
            "must_change_password": False}


@app.get("/api/notifications/active")
def notices():
    return []


@app.get("/api/feedback/unread-summary")
def unread_summary():
    return {"unread_count": 0}


@app.get("/api/__fixture__/calls")
def get_calls():
    return calls


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MODEL_FIXTURE_PORT", "18122")))
