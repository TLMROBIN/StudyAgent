"""Loopback-only student model acceptance fixture using the real chat and quota routes."""
import asyncio
import importlib.util
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from sqlalchemy import select

sandbox = TemporaryDirectory(prefix="studyagent-model-test-")
os.environ.update(
    DATABASE_URL=f"sqlite:///{sandbox.name}/app.db",
    SQLITE_PATH=f"{sandbox.name}/app.db",
    CHROMADB_MODE="persistent",
    CHROMADB_PATH=f"{sandbox.name}/chroma",
    REDIS_URL="redis://127.0.0.1:1/0",
    ANONYMIZED_TELEMETRY="False",
)

spec = importlib.util.spec_from_file_location('chat_tests', Path('tests/test_chat_stream.py'))
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)

from backend.models.llm_account import AccountBillingType, LLMProviderAccount
from backend.models.llm_model import LLMModelConfig, LLMQuotaPolicy, QuotaBillingMode
from backend.models.llm_usage import LLMUsageEvent
from backend.routers import chat
from backend.services.llm_service import LLMCallError, LLMStreamEvent, LLMUsage
from backend.services.rag_service import RetrievalResult
from backend.services.store_service import MemoryStore

factory = helpers._build_session_factory()
student = helpers._create_student(factory)
app = helpers._build_chat_test_client(factory, student).app
calls = Counter()
with factory() as db:
    account = LLMProviderAccount(provider_name='deepseek', display_name='合成上游',
        base_url='http://127.0.0.1:1/v1', api_key='synthetic',
        account_billing_type=AccountBillingType.PAY_AS_YOU_GO)
    offline = LLMProviderAccount(provider_name='deepseek', display_name='离线合成上游',
        base_url='http://127.0.0.1:1/v1', api_key='',
        account_billing_type=AccountBillingType.PAY_AS_YOU_GO)
    db.add_all([account, offline])
    db.flush()
    for order, (key, name, mode, limit) in enumerate([
        ('basic', '基础答疑', 'request_count', 4),
        ('quick', '快速答疑', 'request_count', 1),
        ('reasoning', '推理答疑', 'token_usage', 16000),
        ('retry', '实验答疑', 'request_count', 3),
        ('offline', '离线答疑', 'request_count', 5),
        ('local', '本地答疑', 'free_local', None),
        ('backup', '备用答疑', 'request_count', 6),
        ('vision', '仅拍照识别', 'free_local', None),
    ]):
        model = LLMModelConfig(model_key=key, display_name=name,
            provider_account_id=(offline if key == 'offline' else account).id,
            provider_model='deepseek-v4-flash' if key == 'reasoning' else key,
            sort_order=order, is_primary=order == 0, is_fallback=key == "backup",
            capability_text=(key != 'vision'), capability_vision=(key == 'vision'))
        model.quota_policy = LLMQuotaPolicy(billing_mode=QuotaBillingMode(mode),
            user_daily_request_limit=limit if mode == 'request_count' else None,
            user_daily_token_limit=limit if mode == 'token_usage' else None)
        db.add(model)
    db.commit()

chat.llm_service._session_factory = factory
chat.llm_quota_service.store = MemoryStore()
chat.request_replay_service.store_backend = MemoryStore()
chat.question_cache_service.is_cacheable = lambda **kwargs: False
chat.rag_service.retrieve = lambda *args, **kwargs: RetrievalResult(context='', chunks=[])

async def classify(**kwargs):
    return 'academic'

async def suggestions(**kwargs):
    return []

chat.intent_classify_service.classify_topic = classify
chat.suggested_reply_service.generate = suggestions

async def simulate_provider(provider, messages, **kwargs):
    calls[provider.model] += 1
    await asyncio.sleep(.35)
    if (provider.model in {'basic', 'retry'}) and calls[provider.model] == 1:
        raise LLMCallError(code='upstream_busy', rejected_before_output=True)
    yield LLMStreamEvent('chunk', content='你能先说说题目给出了哪些已知条件吗？',
                         provider_name=provider.name, provider_model=provider.model)
    yield LLMStreamEvent('usage', usage=LLMUsage(prompt_tokens=160, completion_tokens=40, total_tokens=200),
                         provider_name=provider.name, provider_model=provider.model)

chat.llm_service._stream_openai_compatible_events = simulate_provider

@app.get('/api/auth/me')
def profile():
    return {'id': student.id, 'username': student.username, 'full_name': '合成学生',
            'role': 'student', 'must_change_password': False}

@app.get('/api/notifications/active')
def notices():
    return []

@app.get('/api/feedback/unread-summary')
def unread_summary():
    return {"unread_count": 0}

@app.get('/api/__fixture__/evidence')
def evidence():
    with factory() as db:
        return {'calls': calls, 'ledger': [
            {'model': row.model_key, 'request_id': row.request_id, 'requests': row.request_count,
             'tokens': row.total_tokens}
            for row in db.scalars(select(LLMUsageEvent).order_by(LLMUsageEvent.id))]}

@app.post('/api/__fixture__/fill-primary')
def fill_primary():
    with factory() as db:
        model = db.scalar(select(LLMModelConfig).where(LLMModelConfig.model_key == 'basic'))
        for index in range(3):
            chat.llm_quota_service.check_and_reserve(db=db, user=student, model_config=model,
                request_id=f'other-tab-{index}', prompt_messages=[{'role': 'user', 'content': '合成问题'}])
    return {'ok': True}

if __name__ == '__main__':
    uvicorn.run(app, host='127.0.0.1', port=int(os.environ.get('MODEL_FIXTURE_PORT', '18181')))
