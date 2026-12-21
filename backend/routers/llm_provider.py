from datetime import UTC, datetime
import re

import httpx
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import selectinload

from backend.dependencies import CurrentAdmin, DbSession
from backend.models.audit_log import AuditLog
from backend.models.conversation import Message
from backend.models.llm_account import AccountBillingType, LLMProviderAccount
from backend.models.llm_model import LLMModelConfig, LLMQuotaPolicy, QuotaBillingMode
from backend.models.llm_provider import LLMProviderConfig
from backend.models.llm_usage import LLMUsageEvent
from backend.models.system_config import SystemConfig
from backend.models.schemas import (
    LLM_MODEL_KEY_PATTERN,
    LLMModelConfigCreate,
    LLMModelConfigRead,
    LLMModelConfigUpdate,
    LLMProviderAccountCreate,
    LLMProviderAccountRead,
    LLMProviderAccountUpdate,
    LLMProviderCreate,
    LLMProviderRead,
    LLMProviderSelectionUpdate,
    LLMProviderUpdate,
)
from backend.services.audit_service import audit_service
from backend.services.chat_routing_service import (
    CHAT_ROUTING_KEY,
    ORDERED_ROUTE_FIELDS,
    ChatModelAssignments,
    effective_image_keys,
    read_chat_assignments,
)
from backend.services.llm_service import ProviderState, chat_model_menu_query, llm_service
from backend.services.store_service import store

router = APIRouter(prefix="/api/llm-providers", tags=["llm-providers"])


def _read_provider(item: LLMProviderConfig) -> LLMProviderRead:
    return LLMProviderRead(
        id=item.id,
        name=item.name,
        base_url=item.base_url,
        model=item.model,
        has_api_key=bool(item.api_key),
        is_active=item.is_active,
        is_fallback=item.is_fallback,
        created_at=item.created_at,
    )


def _read_account(item: LLMProviderAccount) -> LLMProviderAccountRead:
    return LLMProviderAccountRead(
        id=item.id,
        provider_name=item.provider_name,
        display_name=item.display_name,
        base_url=item.base_url,
        account_billing_type=item.account_billing_type.value,
        is_enabled=item.is_enabled,
        has_api_key=bool(item.api_key),
        created_at=item.created_at,
    )


def _apply_policy(policy: LLMQuotaPolicy, payload) -> None:
    policy.billing_mode = QuotaBillingMode(payload.billing_mode)
    policy.user_daily_request_limit = payload.user_daily_request_limit
    policy.user_daily_token_limit = payload.user_daily_token_limit
    policy.school_daily_request_limit = payload.school_daily_request_limit
    policy.school_daily_token_limit = payload.school_daily_token_limit
    policy.provider_rolling_5h_request_limit = payload.provider_rolling_5h_request_limit
    policy.provider_weekly_request_limit = payload.provider_weekly_request_limit
    policy.max_completion_tokens = payload.max_completion_tokens
    policy.count_cache_hit = payload.count_cache_hit
    policy.fail_closed_on_store_error = payload.fail_closed_on_store_error


def _read_model(item: LLMModelConfig) -> LLMModelConfigRead:
    return LLMModelConfigRead.model_validate(item)


def _ensure_single_flag(db, *, model_key: str, flag: str, exclude_id: int | None = None) -> None:
    # Compare against the intended key so this also works with autoflush disabled.
    stmt = update(LLMModelConfig).where(
        LLMModelConfig.model_key != model_key, getattr(LLMModelConfig, flag).is_(True)
    )
    if exclude_id is not None:
        stmt = stmt.where(LLMModelConfig.id != exclude_id)
    db.execute(stmt.values({flag: False}))


def _lock_provider_account(db, account_id: int) -> None:
    account = select(LLMProviderAccount.id).where(LLMProviderAccount.id == account_id)
    if db.get_bind().dialect.name == "sqlite":
        # SQLite has no row locks. Take its write lock before checking dependencies.
        db.execute(
            update(LLMProviderAccount)
            .where(LLMProviderAccount.id == account_id)
            .values(updated_at=LLMProviderAccount.updated_at)
        )
    if db.scalar(account.with_for_update()) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider account not found")


@router.get("/", response_model=list[LLMProviderRead])
def list_llm_providers(db: DbSession, current_user: CurrentAdmin) -> list[LLMProviderRead]:
    items = db.scalars(select(LLMProviderConfig).order_by(LLMProviderConfig.id.asc())).all()
    return [_read_provider(item) for item in items]


@router.get("/accounts", response_model=list[LLMProviderAccountRead])
def list_provider_accounts(db: DbSession, current_user: CurrentAdmin) -> list[LLMProviderAccountRead]:
    items = db.scalars(select(LLMProviderAccount).order_by(LLMProviderAccount.id.asc())).all()
    return [_read_account(item) for item in items]


@router.post("/accounts", response_model=LLMProviderAccountRead, status_code=status.HTTP_201_CREATED)
def create_provider_account(
    payload: LLMProviderAccountCreate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> LLMProviderAccountRead:
    api_key = payload.api_key.strip()
    if not api_key:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="API key cannot be empty")
    item = LLMProviderAccount(
        provider_name=payload.provider_name.strip(),
        display_name=payload.display_name.strip(),
        base_url=payload.base_url.strip().rstrip("/"),
        api_key=api_key,
        account_billing_type=AccountBillingType(payload.account_billing_type),
        is_enabled=payload.is_enabled,
        created_by=current_user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="create_llm_provider_account",
        target_type="llm_provider_account",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"provider_name": item.provider_name, "base_url": item.base_url},
    )
    return _read_account(item)


@router.put("/accounts/{account_id}", response_model=LLMProviderAccountRead)
def update_provider_account(
    account_id: int,
    payload: LLMProviderAccountUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> LLMProviderAccountRead:
    _lock_provider_account(db, account_id)
    item = db.get(LLMProviderAccount, account_id)
    if not payload.is_enabled:
        keys = _referenced_model_keys(db)
        if db.scalar(select(LLMModelConfig.id).where(
            LLMModelConfig.provider_account_id == account_id,
            LLMModelConfig.is_enabled.is_(True),
            LLMModelConfig.model_key.in_(keys),
        ).limit(1)) is not None:
            raise HTTPException(409, "该账户仍有已分配的模型用途，请先调整模型用途。")
    item.provider_name = payload.provider_name.strip()
    item.display_name = payload.display_name.strip()
    item.base_url = payload.base_url.strip().rstrip("/")
    item.account_billing_type = AccountBillingType(payload.account_billing_type)
    item.is_enabled = payload.is_enabled
    if payload.api_key is not None and payload.api_key.strip():
        item.api_key = payload.api_key.strip()
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="update_llm_provider_account",
        target_type="llm_provider_account",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"provider_name": item.provider_name, "base_url": item.base_url},
    )
    return _read_account(item)


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_provider_account(
    account_id: int,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> None:
    _lock_provider_account(db, account_id)
    for reference, detail in (
        (LLMModelConfig, "该供应商账户仍被模型配置引用，无法删除。"),
        (LLMUsageEvent, "该供应商账户仍被历史用量记录引用，无法删除。"),
    ):
        if db.scalar(select(select(reference.id).where(reference.provider_account_id == account_id).exists())):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    history = select(AuditLog.id).where(
        AuditLog.action.in_(("update_llm_model_config", "delete_llm_model_config")),
        AuditLog.detail["previous_provider_account_id"].as_integer() == account_id,
    )
    if db.scalar(select(history.exists())):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="该供应商账户仍被历史模型配置引用，无法删除。")

    db.execute(delete(LLMProviderAccount).where(LLMProviderAccount.id == account_id))
    audit_service.log(
        db,
        actor=current_user,
        action="delete_llm_provider_account",
        target_type="llm_provider_account",
        target_id=str(account_id),
        result="success",
        ip_address=request.client.host if request.client else None,
    )


@router.get("/models", response_model=list[LLMModelConfigRead])
def list_model_configs(db: DbSession, current_user: CurrentAdmin) -> list[LLMModelConfigRead]:
    items = db.scalars(
        select(LLMModelConfig)
        .options(selectinload(LLMModelConfig.quota_policy))
        .where(LLMModelConfig.archived_at.is_(None))
        .order_by(LLMModelConfig.sort_order.asc(), LLMModelConfig.id.asc())
    ).all()
    return [_read_model(item) for item in items]


@router.get("/models/routing")
def read_model_routing(db: DbSession, current_user: CurrentAdmin) -> dict:
    models = db.scalars(select(LLMModelConfig)
                        .options(selectinload(LLMModelConfig.provider_account))
                        .where(LLMModelConfig.archived_at.is_(None))
                        .order_by(LLMModelConfig.sort_order, LLMModelConfig.id)).all()
    model_keys = [model.model_key for model in models]
    model_ids = [model.id for model in models]
    # Read each history table once for the list. Deletion rechecks references under its write lock.
    message_keys = set(db.scalars(select(Message.llm_model_key)
                                 .where(Message.llm_model_key.in_(model_keys)).distinct()))
    usage_refs = db.execute(select(
        LLMUsageEvent.model_config_id, LLMUsageEvent.model_key, LLMUsageEvent.actual_model_key,
    ).where(
        LLMUsageEvent.model_config_id.in_(model_ids)
        | LLMUsageEvent.model_key.in_(model_keys)
        | LLMUsageEvent.actual_model_key.in_(model_keys)
    ).distinct()).all()
    usage_ids = {model_id for model_id, _, _ in usage_refs}
    usage_keys = {key for _, selected_key, actual_key in usage_refs for key in (selected_key, actual_key)}
    menu = sorted(
        (model for model in models if model.is_enabled and model.capability_text),
        key=lambda model: (not model.is_primary, model.sort_order, model.id),
    )
    default_key = menu[0].model_key if menu else llm_service.DEFAULT_CHAT_MODEL_KEY
    available_text = [model for model in menu if _has_enabled_account(model)]
    text_by_key = {model.model_key: model for model in available_text}
    vision = [model for model in models if model.is_enabled and model.capability_vision]
    direct_image_keys = {model.model_key for model in vision if _has_enabled_account(model)}
    assignments = read_chat_assignments(db)
    image_keys = effective_image_keys(db, assignments)
    fallbacks = [text_by_key[key] for key in assignments.answer_fallback_keys if key in text_by_key]
    default_text_keys = ([default_key] if default_key in text_by_key else []) + [
        model.model_key for model in fallbacks if model.model_key != default_key
    ]
    settings = llm_service.settings
    topic_primary = assignments.effective_topic_primary(settings)
    topic_keys = assignments.topic_keys(settings)
    topic_routes = [
        {
            "role": "primary" if key == topic_primary else "fallback",
            "model_key": key,
            "source": "settings" if key == topic_primary and "topic_primary_key" not in assignments.model_fields_set else "admin",
            "configured": any(model.model_key == key for model in available_text),
        }
        for key in topic_keys
    ]
    return {
        "default_key": default_key,
        "builtin_default": not menu,
        "student_keys": [
            model.model_key for model in menu
            if assignments.allows_student_model(model.model_key)
        ],
        "assignments": {
            **assignments.model_dump(), "topic_primary_key": topic_primary or None, "image_keys": image_keys,
        },
        "direct_text_keys": [model.model_key for model in available_text],
        "fallback_keys": [model.model_key for model in fallbacks],
        "default_text_chain": default_text_keys,
        "manual_text_fallback_keys": {
            model.model_key: [fallback.model_key for fallback in fallbacks if (
                fallback.provider_account_id != model.provider_account_id
                and fallback.provider_account.provider_name == model.provider_account.provider_name
                and fallback.provider_model == model.provider_model
            )]
            for model in menu if model.provider_account is not None
        },
        "image_keys": [key for key in image_keys if key in direct_image_keys],
        "direct_image_keys": sorted(direct_image_keys),
        "image_first_keys": [model.model_key for model in vision if model.vision_understanding_priority],
        "image_preferred_keys": [
            model.model_key for model in available_text if model.capability_vision and model.vision_understanding_priority and (
                model.model_key == default_key or assignments.allows_student_model(model.model_key)
            )
        ],
        "topic_keys": topic_keys,
        "topic_routes": topic_routes,
        "delete_blockers": {
            model.model_key: _model_delete_blockers(
                model, topic_primary, default_key if menu else None,
                model.model_key in message_keys,
                model.id in usage_ids or model.model_key in usage_keys,
            )
            for model in models
        },
    }


@router.put("/models/routing")
def update_model_routing(
    payload: ChatModelAssignments, db: DbSession, current_user: CurrentAdmin, request: Request,
) -> dict:
    _lock_model_assignments(db)
    old = read_chat_assignments(db)
    payload = old.model_copy(update=payload.model_dump(exclude_unset=True))
    if "image_keys" not in payload.model_fields_set:
        payload.image_keys = effective_image_keys(db, payload)
    text = db.scalars(chat_model_menu_query().options(selectinload(LLMModelConfig.provider_account))).all()
    direct_keys = {model.model_key for model in text if _has_enabled_account(model)}
    student_keys = set(payload.student_keys or ())
    student_eligible = direct_keys | ({text[0].model_key} if text else set())
    if len(student_keys) != len(payload.student_keys or ()) or not student_keys <= student_eligible:
        raise HTTPException(422, "学生可选模型必须启用、支持文本并配置可用的供应商账户。")
    if payload.student_keys is not None and (not text or text[0].model_key not in student_keys):
        raise HTTPException(422, "学生可选模型须包含当前默认答疑模型。")
    if (
        payload.topic_primary_key and payload.topic_primary_key not in direct_keys
        and payload.topic_primary_key != old.effective_topic_primary(llm_service.settings)
    ):
        raise HTTPException(422, "学科判断主模型必须启用、支持文本并配置可用的供应商账户。")
    if payload.effective_topic_primary(llm_service.settings) in payload.topic_fallback_keys:
        raise HTTPException(422, "学科判断主模型不能同时列为备用。")
    models = db.scalars(select(LLMModelConfig).options(selectinload(LLMModelConfig.provider_account)).where(
        LLMModelConfig.archived_at.is_(None), LLMModelConfig.is_enabled.is_(True),
        LLMModelConfig.capability_vision.is_(True),
    )).all()
    image_keys = {model.model_key for model in models if _has_enabled_account(model)}
    for keys, eligible, label in (
        (payload.answer_fallback_keys, direct_keys, "备用答疑"),
        (payload.image_keys, image_keys, "图片识别"),
        (payload.topic_fallback_keys, direct_keys, "备用学科判断"),
    ):
        if len(set(keys)) != len(keys) or not set(keys) <= eligible:
            raise HTTPException(422, f"{label}模型须互不重复、启用、支持相应用途并配置可用的供应商账户。")
    _save_model_assignments(db, payload, current_user.id)
    audit_service.log(
        db, actor=current_user, action="update_chat_model_assignments", target_type="system_config",
        target_id=CHAT_ROUTING_KEY, result="success",
        ip_address=request.client.host if request.client else None,
        detail={"old": old.model_dump(), "new": payload.model_dump()},
    )
    return read_model_routing(db, current_user)


def _save_model_assignments(db, assignments: ChatModelAssignments, user_id: int) -> None:
    row = db.get(SystemConfig, CHAT_ROUTING_KEY)
    if row is None:
        row = SystemConfig(key=CHAT_ROUTING_KEY)
        db.add(row)
    exclude = {"topic_primary_key", "image_keys"} - assignments.model_fields_set
    row.value = assignments.model_dump_json(exclude=exclude)
    row.updated_by = user_id


def _lock_model_assignments(db) -> None:
    if db.get_bind().dialect.name == "sqlite":
        # Serialize routing edits with model/account writers, even before the first assignment.
        db.execute(update(SystemConfig).where(SystemConfig.key == CHAT_ROUTING_KEY)
                   .values(updated_at=SystemConfig.updated_at))
    else:
        db.execute(select(LLMProviderAccount.id).order_by(LLMProviderAccount.id).with_for_update()).all()


def _validate_student_default(db) -> None:
    assignments = read_chat_assignments(db)
    if assignments.student_keys is not None:
        default_key = db.scalar(chat_model_menu_query().with_only_columns(LLMModelConfig.model_key).limit(1))
        if not assignments.allows_student_model(default_key):
            raise HTTPException(409, "请先将新的默认答疑模型加入学生可选名单。")


def _referenced_model_keys(db) -> set[str]:
    assignments = read_chat_assignments(db)
    return (
        set(assignments.student_keys or ()) | set(assignments.topic_keys(llm_service.settings))
        | set(assignments.answer_fallback_keys) | set(assignments.image_keys)
    )


def _model_history_queries(model):
    return (
        select(Message.id).where(Message.llm_model_key == model.model_key).exists(),
        select(LLMUsageEvent.id).where(
            (LLMUsageEvent.model_config_id == model.id) | (LLMUsageEvent.model_key == model.model_key)
            | (LLMUsageEvent.actual_model_key == model.model_key),
        ).exists(),
    )


def _model_has_history(db, item: LLMModelConfig) -> bool:
    messages, usage = _model_history_queries(item)
    return db.scalar(select(messages | usage))


def _model_delete_blockers(item, topic_primary, default_key, has_message, has_usage):
    return [reason for reason, active in (
        ("topic_primary", item.model_key == topic_primary),
        ("default_answer", item.model_key == default_key),
        ("message_history", has_message),
        ("usage_history", has_usage),
    ) if active]


def _has_enabled_account(model: LLMModelConfig) -> bool:
    account = model.provider_account
    return bool(account and account.is_enabled and account.base_url and account.api_key)


@router.post("/models/{model_id}/probe")
async def probe_model_config(model_id: int, db: DbSession, current_user: CurrentAdmin) -> dict:
    model = db.get(LLMModelConfig, model_id)
    if model is None or model.archived_at is not None:
        raise HTTPException(status_code=404, detail="模型配置已不存在，请刷新列表")
    account = model.provider_account
    if account is None or not account.base_url or not account.api_key:
        raise HTTPException(status_code=422, detail="请先保存供应商地址和 API Key")
    try:
        url = httpx.URL(account.base_url)
    except httpx.InvalidURL:
        raise HTTPException(status_code=422, detail="供应商 Base URL 格式无效") from None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
        raise HTTPException(status_code=422, detail="供应商 Base URL 需为有效的 HTTP 或 HTTPS 地址")

    provider = ProviderState(name=account.provider_name, base_url=account.base_url, api_key=account.api_key, model=model.provider_model)
    text, vision = model.capability_text, model.capability_vision
    db.rollback()
    try:
        allowed = store.hit_sliding_window(f"admin:model-probe:{model_id}", limit=1, window_seconds=12)
    except Exception:
        raise HTTPException(status_code=503, detail="暂时无法开始测试，请稍后重试") from None
    if not allowed:
        raise HTTPException(status_code=429, detail="同一模型的连接测试间隔为 12 秒，请稍后重试")
    return await llm_service.probe_saved_model(provider, text=text, vision=vision)


def _validate_model_key(model_key: str, existing_key: str | None = None) -> None:
    if model_key != existing_key and not re.fullmatch(LLM_MODEL_KEY_PATTERN, model_key):
        raise RequestValidationError([{
            "type": "string_pattern_mismatch",
            "loc": ("body", "model_key"),
            "msg": "模型标识只允许小写英文字母、数字、下划线和连字符。已有标识可以原样保留。",
            "input": model_key,
            "ctx": {"pattern": LLM_MODEL_KEY_PATTERN},
        }])


@router.post("/models", response_model=LLMModelConfigRead, status_code=status.HTTP_201_CREATED)
def create_model_config(
    payload: LLMModelConfigCreate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> LLMModelConfigRead:
    _lock_provider_account(db, payload.provider_account_id)
    existing = db.scalar(
        select(LLMModelConfig).where(LLMModelConfig.model_key == payload.model_key).with_for_update()
    )
    _validate_model_key(payload.model_key, existing.model_key if existing and existing.archived_at else None)
    if existing is not None and existing.archived_at is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Model key already exists")

    values = dict(
        display_name=payload.display_name.strip(),
        description=payload.description.strip(),
        provider_account_id=payload.provider_account_id,
        provider_model=payload.provider_model.strip(),
        capability_text=payload.capability_text,
        capability_vision=payload.capability_vision,
        vision_understanding_priority=payload.vision_understanding_priority,
        is_enabled=payload.is_enabled,
        is_primary=payload.is_primary,
        is_fallback=payload.is_fallback,
        sort_order=payload.sort_order,
    )
    if existing is None:
        item = LLMModelConfig(model_key=payload.model_key, created_by=current_user.id, **values)
    else:
        item = existing
        for field, value in values.items():
            setattr(item, field, value)
        item.archived_at = None
    policy = item.quota_policy or LLMQuotaPolicy(model_config=item)
    _apply_policy(policy, payload.quota_policy)
    db.add_all((item, policy))
    # The most recently selected primary wins.
    if payload.is_primary:
        _ensure_single_flag(db, model_key=payload.model_key, flag="is_primary")
    if payload.is_fallback:
        _ensure_single_flag(db, model_key=payload.model_key, flag="is_fallback")
    db.flush()
    _validate_student_default(db)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="reactivate_llm_model_config" if existing is not None else "create_llm_model_config",
        target_type="llm_model_config",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"model_key": item.model_key, "billing_mode": policy.billing_mode.value},
    )
    return _read_model(item)


@router.put("/models/{model_id}", response_model=LLMModelConfigRead)
def update_model_config(
    model_id: int,
    payload: LLMModelConfigUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> LLMModelConfigRead:
    _lock_provider_account(db, payload.provider_account_id)
    item = db.scalar(
        select(LLMModelConfig).options(selectinload(LLMModelConfig.quota_policy)).where(LLMModelConfig.id == model_id)
    )
    if not item or item.archived_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model config not found")
    _validate_model_key(payload.model_key, item.model_key)
    duplicate = db.scalar(
        select(LLMModelConfig).where(LLMModelConfig.model_key == payload.model_key, LLMModelConfig.id != model_id)
    )
    if duplicate:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Model key already exists")
    old_detail = {
        "model_key": item.model_key,
        "enabled": item.is_enabled,
        "vision_understanding_priority": item.vision_understanding_priority,
        "billing_mode": item.quota_policy.billing_mode.value if item.quota_policy else None,
    }
    assignments = read_chat_assignments(db)
    referenced = item.model_key in _referenced_model_keys(db)
    if payload.model_key != item.model_key and (referenced or _model_has_history(db, item)):
        raise HTTPException(409, "该模型被用途或历史答疑引用，无法更改模型标识。")
    text_keys = (
        set(assignments.student_keys or ()) | set(assignments.topic_keys(llm_service.settings))
        | set(assignments.answer_fallback_keys)
    )
    if referenced:
        account = db.get(LLMProviderAccount, payload.provider_account_id)
        loses_capability = (
            (item.model_key in text_keys and item.capability_text and not payload.capability_text)
            or (item.model_key in assignments.image_keys and not payload.capability_vision)
        )
        if loses_capability or (item.is_enabled and not (
            payload.is_enabled and account.is_enabled and account.base_url and account.api_key
        )):
            raise HTTPException(409, "该模型仍有已分配用途，请先调整模型用途。")
    previous_provider_account_id = item.provider_account_id
    item.model_key = payload.model_key
    item.display_name = payload.display_name.strip()
    item.description = payload.description.strip()
    item.provider_account_id = payload.provider_account_id
    item.provider_model = payload.provider_model.strip()
    item.capability_text = payload.capability_text
    item.capability_vision = payload.capability_vision
    item.vision_understanding_priority = payload.vision_understanding_priority
    item.is_enabled = payload.is_enabled
    item.is_primary = payload.is_primary
    item.is_fallback = payload.is_fallback
    item.sort_order = payload.sort_order
    policy = item.quota_policy or LLMQuotaPolicy(model_config=item)
    _apply_policy(policy, payload.quota_policy)
    db.add(item)
    db.add(policy)
    # The most recently selected primary wins.
    if payload.is_primary:
        _ensure_single_flag(db, model_key=payload.model_key, flag="is_primary", exclude_id=item.id)
    if payload.is_fallback:
        _ensure_single_flag(db, model_key=payload.model_key, flag="is_fallback", exclude_id=item.id)
    db.flush()
    _validate_student_default(db)
    detail = {"old": old_detail, "new": {"model_key": item.model_key, "billing_mode": policy.billing_mode.value}}
    if previous_provider_account_id != item.provider_account_id:
        # A request already using the previous account may still settle against it.
        detail["previous_provider_account_id"] = previous_provider_account_id
    audit_service.log(
        db,
        actor=current_user,
        action="update_llm_model_config",
        target_type="llm_model_config",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail=detail,
    )
    return _read_model(item)


@router.delete("/models/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_model_config(
    model_id: int,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> None:
    _lock_model_assignments(db)
    item = db.get(LLMModelConfig, model_id)
    if not item or item.archived_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model config not found")
    assignments = read_chat_assignments(db)
    default_key = db.scalar(chat_model_menu_query().with_only_columns(LLMModelConfig.model_key).limit(1))
    if item.model_key == default_key:
        raise HTTPException(409, "请先设置接替的默认答疑模型，再删除当前主模型。")
    if item.model_key == assignments.effective_topic_primary(llm_service.settings):
        raise HTTPException(409, "请先更换或清空学科判断主模型，再删除当前主模型。")

    updates = {}
    for field in ("student_keys", *ORDERED_ROUTE_FIELDS):
        keys = getattr(assignments, field)
        if keys is not None and item.model_key in keys:
            updates[field] = [key for key in keys if key != item.model_key]
    if updates:
        _save_model_assignments(db, assignments.model_copy(update=updates), current_user.id)

    archived = _model_has_history(db, item)
    detail = {
        "model_key": item.model_key,
        "display_name": item.display_name,
        "previous_provider_account_id": item.provider_account_id,
        "archived": archived,
    }
    if archived:
        item.archived_at = datetime.now(UTC)
        item.is_enabled = item.is_primary = item.is_fallback = False
    else:
        db.delete(item)
    audit_service.log(
        db,
        actor=current_user,
        action="delete_llm_model_config",
        target_type="llm_model_config",
        target_id=str(model_id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail=detail,
    )


@router.post("/", response_model=LLMProviderRead, status_code=status.HTTP_201_CREATED)
def create_llm_provider(
    payload: LLMProviderCreate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> LLMProviderRead:
    item = LLMProviderConfig(
        name=payload.name.strip(),
        base_url=payload.base_url.strip().rstrip("/"),
        api_key=payload.api_key.strip(),
        model=payload.model.strip(),
        created_by=current_user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="create_llm_provider",
        target_type="llm_provider",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"name": item.name, "model": item.model, "base_url": item.base_url},
    )
    return _read_provider(item)


@router.put("/{provider_id}", response_model=LLMProviderRead)
def update_llm_provider(
    provider_id: int,
    payload: LLMProviderUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> LLMProviderRead:
    item = db.get(LLMProviderConfig, provider_id)
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider not found")

    item.name = payload.name.strip()
    item.base_url = payload.base_url.strip().rstrip("/")
    item.model = payload.model.strip()
    if payload.api_key is not None:
        new_key = payload.api_key.strip()
        if not new_key:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="API key cannot be empty")
        item.api_key = new_key
    db.add(item)
    db.commit()
    db.refresh(item)
    audit_service.log(
        db,
        actor=current_user,
        action="update_llm_provider",
        target_type="llm_provider",
        target_id=str(item.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"name": item.name, "model": item.model, "base_url": item.base_url},
    )
    return _read_provider(item)


@router.post("/selection", response_model=list[LLMProviderRead])
def select_llm_providers(
    payload: LLMProviderSelectionUpdate,
    db: DbSession,
    current_user: CurrentAdmin,
    request: Request,
) -> list[LLMProviderRead]:
    if payload.fallback_provider_id is not None and payload.fallback_provider_id == payload.active_provider_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Fallback provider must differ")

    active = db.get(LLMProviderConfig, payload.active_provider_id)
    if not active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active provider not found")

    fallback = None
    if payload.fallback_provider_id is not None:
        fallback = db.get(LLMProviderConfig, payload.fallback_provider_id)
        if not fallback:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fallback provider not found")

    items = db.scalars(select(LLMProviderConfig)).all()
    for item in items:
        item.is_active = item.id == active.id
        item.is_fallback = fallback is not None and item.id == fallback.id
        db.add(item)
    db.commit()
    for item in items:
        db.refresh(item)

    audit_service.log(
        db,
        actor=current_user,
        action="select_llm_providers",
        target_type="llm_provider",
        target_id=str(active.id),
        result="success",
        ip_address=request.client.host if request.client else None,
        detail={"active_provider_id": active.id, "fallback_provider_id": fallback.id if fallback else None},
    )
    return [_read_provider(item) for item in sorted(items, key=lambda provider: provider.id)]
