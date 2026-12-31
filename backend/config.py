from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = Field(default="StudyAgent API", alias="APP_NAME")
    app_env: str = Field(default="development", alias="APP_ENV")
    api_prefix: str = Field(default="/api", alias="API_PREFIX")
    web_base_path: str = Field(default="/", alias="WEB_BASE_PATH")
    cors_origins: str = Field(default="http://localhost:5173,http://127.0.0.1:5173", alias="CORS_ORIGINS")
    # 只有直连对端落在这些网段（本机 / Docker 内网的 nginx）时才信任 X-Real-IP
    trusted_proxy_cidrs: str = Field(default="127.0.0.0/8,::1/128,172.16.0.0/12", alias="TRUSTED_PROXY_CIDRS")

    jwt_secret_key: str = Field(default="studyagent-dev-secret", alias="JWT_SECRET_KEY", repr=False)
    data_encryption_key: str | None = Field(default=None, alias="DATA_ENCRYPTION_KEY", repr=False)
    data_encryption_key_file: str = Field(default="data/secrets/provider.key", alias="DATA_ENCRYPTION_KEY_FILE")
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_expire_minutes: int = Field(default=30, alias="ACCESS_TOKEN_EXPIRE_MINUTES")
    refresh_token_expire_days: int = Field(default=7, alias="REFRESH_TOKEN_EXPIRE_DAYS")

    oidc_enabled: bool = Field(default=False, alias="OIDC_ENABLED")
    # 本机（无 Keycloak）临时登录开关：仅开放 /api/auth/local/login，默认关闭。
    # 只应在宿主机直跑进程中经环境变量打开；Docker/远端生产保持默认。
    local_password_login_enabled: bool = Field(default=False, alias="LOCAL_PASSWORD_LOGIN_ENABLED")
    oidc_issuer: str = Field(default="http://10.50.159.62/auth/realms/school-platform", alias="OIDC_ISSUER")
    oidc_client_id: str = Field(default="studyagent", alias="OIDC_CLIENT_ID")
    oidc_client_secret: str | None = Field(default=None, alias="OIDC_CLIENT_SECRET")
    oidc_redirect_uri: str = Field(
        default="http://10.50.159.62/studyagent/api/auth/oidc/callback",
        alias="OIDC_REDIRECT_URI",
    )
    oidc_scope: str = Field(default="openid profile email", alias="OIDC_SCOPE")
    campus_sso_token_url: str = ""
    campus_sso_school_id: str = ""
    campus_sso_project_id: str = ""
    campus_sso_allow_http: bool = False
    campus_sso_auto_create_students: bool = False
    campus_sso_allow_unlisted_students: bool = False
    campus_sso_blocked_student_numbers: str = ""
    campus_sso_auto_create_teachers: bool = False

    bootstrap_admin_username: str = Field(default="admin", alias="BOOTSTRAP_ADMIN_USERNAME")
    bootstrap_admin_password: str = Field(default="StudyAgent123", alias="BOOTSTRAP_ADMIN_PASSWORD")

    database_url: str | None = Field(default=None, alias="DATABASE_URL")
    sqlite_path: str = Field(default="data/studyagent.db", alias="SQLITE_PATH")
    chromadb_path: str = Field(default="data/chromadb", alias="CHROMADB_PATH")
    chromadb_mode: str = Field(default="persistent", alias="CHROMADB_MODE")
    chromadb_host: str = Field(default="127.0.0.1", alias="CHROMADB_HOST")
    chromadb_port: int = Field(default=8000, alias="CHROMADB_PORT")
    chromadb_ssl: bool = Field(default=False, alias="CHROMADB_SSL")
    chromadb_collection_prefix: str = Field(default="studyagent", alias="CHROMADB_COLLECTION_PREFIX")
    upload_path: str = Field(default="data/uploads", alias="UPLOAD_PATH")
    document_backup_path: str = Field(default="data/document_backups", alias="DOCUMENT_BACKUP_PATH")
    task_artifact_path: str = Field(default="data/tasks", alias="TASK_ARTIFACT_PATH")
    chat_attachment_path: str = Field(default="data/chat_attachments", alias="CHAT_ATTACHMENT_PATH")
    feedback_attachment_path: str = Field(default="data/feedback_attachments", alias="FEEDBACK_ATTACHMENT_PATH")

    redis_url: str = Field(default="redis://redis:6379/0", alias="REDIS_URL")
    celery_broker_url: str = Field(default="redis://redis:6379/1", alias="CELERY_BROKER_URL")
    celery_result_backend: str = Field(default="redis://redis:6379/2", alias="CELERY_RESULT_BACKEND")
    redis_key_prefix: str = Field(default="studyagent", alias="REDIS_KEY_PREFIX")
    redis_connect_timeout_seconds: float = Field(default=1.0, alias="REDIS_CONNECT_TIMEOUT_SECONDS")

    llm_primary_name: str = Field(default="minimax", alias="LLM_PRIMARY_NAME")
    llm_primary_base_url: str | None = Field(default="https://api.minimaxi.com/v1", alias="LLM_PRIMARY_BASE_URL")
    llm_primary_api_key: str | None = Field(default=None, alias="LLM_PRIMARY_API_KEY")
    llm_primary_model: str = Field(default="MiniMax-M2.7-highspeed", alias="LLM_PRIMARY_MODEL")

    llm_fallback_name: str = Field(default="qwen", alias="LLM_FALLBACK_NAME")
    llm_fallback_base_url: str | None = Field(default=None, alias="LLM_FALLBACK_BASE_URL")
    llm_fallback_api_key: str | None = Field(default=None, alias="LLM_FALLBACK_API_KEY")
    llm_fallback_model: str = Field(default="qwen-plus", alias="LLM_FALLBACK_MODEL")

    topic_classifier_primary_model_key: str = Field(
        default="minimax-m3-1-flash", alias="TOPIC_CLASSIFIER_PRIMARY_MODEL_KEY",
    )

    llm_max_qps: int = Field(default=10, alias="LLM_MAX_QPS")
    llm_request_timeout_seconds: int = Field(default=30, alias="LLM_REQUEST_TIMEOUT_SECONDS")
    chat_image_vision_timeout_seconds: int = Field(default=60, alias="CHAT_IMAGE_VISION_TIMEOUT_SECONDS")
    llm_vision_request_timeout_seconds: int | None = Field(default=None, alias="LLM_VISION_REQUEST_TIMEOUT_SECONDS")
    llm_circuit_breaker_threshold: int = Field(default=3, alias="LLM_CIRCUIT_BREAKER_THRESHOLD")
    llm_circuit_breaker_seconds: int = Field(default=60, alias="LLM_CIRCUIT_BREAKER_SECONDS")
    hot_question_cache_ttl_seconds: int = Field(default=1800, alias="HOT_QUESTION_CACHE_TTL_SECONDS")
    chat_request_replay_ttl_seconds: int = Field(default=900, alias="CHAT_REQUEST_REPLAY_TTL_SECONDS")
    chat_teach_back_enabled: bool = Field(default=False, alias="CHAT_TEACH_BACK_ENABLED")
    chat_teach_back_student_ids: str = Field(default="", alias="CHAT_TEACH_BACK_STUDENT_IDS")
    chat_teach_back_model_keys: str = Field(default="", alias="CHAT_TEACH_BACK_MODEL_KEYS")
    chat_teach_back_token_model_keys: str = Field(default="", alias="CHAT_TEACH_BACK_TOKEN_MODEL_KEYS")
    chat_teach_back_free_local_model_keys: str = Field(default="", alias="CHAT_TEACH_BACK_FREE_LOCAL_MODEL_KEYS")
    chat_teach_back_classifier_key: str = Field(default="", alias="CHAT_TEACH_BACK_CLASSIFIER_KEY")
    chat_teach_back_retry_model_keys: str = Field(default="", alias="CHAT_TEACH_BACK_RETRY_MODEL_KEYS")
    chat_teach_back_redis_run_id: str = Field(default="", alias="CHAT_TEACH_BACK_REDIS_RUN_ID")
    chat_teach_back_max_probes: int = Field(default=2, ge=1, le=2, alias="CHAT_TEACH_BACK_MAX_PROBES")

    queue_max_waiting: int = Field(default=200, alias="QUEUE_MAX_WAITING")
    queue_max_concurrent: int = Field(default=20, alias="QUEUE_MAX_CONCURRENT")
    ingest_soft_time_limit_seconds: int = Field(default=540, alias="INGEST_SOFT_TIME_LIMIT_SECONDS")
    ingest_hard_time_limit_seconds: int = Field(default=600, alias="INGEST_HARD_TIME_LIMIT_SECONDS")
    ingest_poll_interval_seconds: int = Field(default=2, alias="INGEST_POLL_INTERVAL_SECONDS")
    pdf_parser_backend: str = Field(default="auto", alias="PDF_PARSER_BACKEND")
    mineru_python_bin: str = Field(default="/tmp/mineru-venv/bin/python", alias="MINERU_PYTHON_BIN")
    mineru_backend: str = Field(default="pipeline", alias="MINERU_BACKEND")
    mineru_parse_method: str = Field(default="auto", alias="MINERU_PARSE_METHOD")
    mineru_lang: str = Field(default="ch", alias="MINERU_LANG")
    mineru_device: str = Field(default="cuda", alias="MINERU_DEVICE")
    mineru_device_mode: str = Field(default="cuda", alias="MINERU_DEVICE_MODE")
    mineru_model_source: str = Field(default="local", alias="MINERU_MODEL_SOURCE")
    mineru_require_gpu_proof: bool = Field(default=True, alias="MINERU_REQUIRE_GPU_PROOF")
    mineru_parse_timeout_seconds: int = Field(default=480, alias="MINERU_PARSE_TIMEOUT_SECONDS")
    mineru_parse_warn_seconds: int = Field(default=240, alias="MINERU_PARSE_WARN_SECONDS")

    # MinerU remote API backend (PDF_PARSER_BACKEND="mineru_remote").
    # Provider degradation chain: MinerU official → 302.ai free → 302.ai paid.
    mineru_remote_api_key: str | None = Field(default=None, alias="MINERU_REMOTE_API_KEY")
    mineru_remote_api_base: str = Field(default="https://mineru.net", alias="MINERU_REMOTE_API_BASE")
    mineru_remote_model_version: str = Field(default="vlm", alias="MINERU_REMOTE_MODEL_VERSION")
    mineru_remote_302_api_key: str | None = Field(default=None, alias="MINERU_REMOTE_302_API_KEY")
    mineru_remote_302_base: str = Field(default="https://api.302.ai", alias="MINERU_REMOTE_302_BASE")
    # Optional base URL where local files are already reachable by remote providers
    # (302.ai only accepts file URLs, not uploads). Leave empty to skip 302 providers.
    mineru_remote_public_base_url: str = Field(default="", alias="MINERU_REMOTE_PUBLIC_BASE_URL")
    # Self-hosted relay (阿里云 nginx → 127.0.0.1:9100) that stages local files at a
    # public URL for URL-only providers (302_free / 302_paid). Preferred over
    # MINERU_REMOTE_PUBLIC_BASE_URL when both base URL and token are configured.
    mineru_remote_relay_base_url: str = Field(default="", alias="MINERU_REMOTE_RELAY_BASE_URL")
    mineru_remote_relay_token: str = Field(default="", alias="MINERU_REMOTE_RELAY_TOKEN")
    mineru_remote_poll_interval_seconds: int = Field(default=5, alias="MINERU_REMOTE_POLL_INTERVAL_SECONDS")
    mineru_remote_timeout_seconds: int = Field(default=600, alias="MINERU_REMOTE_TIMEOUT_SECONDS")
    mineru_remote_providers: str = Field(default="official,302_free,302_paid", alias="MINERU_REMOTE_PROVIDERS")

    upload_max_bytes: int = Field(default=50 * 1024 * 1024, alias="UPLOAD_MAX_BYTES")
    chat_upload_max_bytes: int = Field(default=10 * 1024 * 1024, alias="CHAT_UPLOAD_MAX_BYTES")
    chat_allowed_image_mime_types: str = Field(
        default="image/png,image/jpeg,image/webp,image/gif",
        alias="CHAT_ALLOWED_IMAGE_MIME_TYPES",
    )
    chat_image_ocr_backend: str = Field(default="hybrid", alias="CHAT_IMAGE_OCR_BACKEND")
    chat_image_ocr_timeout_seconds: int = Field(default=45, alias="CHAT_IMAGE_OCR_TIMEOUT_SECONDS")
    chat_image_preprocess_min_long_edge: int = Field(default=1200, alias="CHAT_IMAGE_PREPROCESS_MIN_LONG_EDGE")
    chat_image_preprocess_max_long_edge: int = Field(default=2400, alias="CHAT_IMAGE_PREPROCESS_MAX_LONG_EDGE")
    chat_image_preprocess_jpeg_quality: int = Field(default=92, alias="CHAT_IMAGE_PREPROCESS_JPEG_QUALITY")
    chat_image_pdf_dpi: float = Field(default=300.0, alias="CHAT_IMAGE_PDF_DPI")
    allowed_upload_extensions: str = Field(default=".pdf,.docx,.txt,.md,.tex", alias="ALLOWED_UPLOAD_EXTENSIONS")
    allowed_upload_mime_types: str = Field(
        default=(
            "application/pdf,"
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document,"
            "text/plain,"
            "text/markdown,"
            "text/x-markdown,"
            "text/x-tex,"
            "application/x-tex"
        ),
        alias="ALLOWED_UPLOAD_MIME_TYPES",
    )

    embedding_model_name: str = Field(default="bge-small-zh-v1.5", alias="EMBEDDING_MODEL_NAME")
    embedding_dimension: int = Field(default=128, alias="EMBEDDING_DIMENSION")
    embedding_device: str = Field(default="auto", alias="EMBEDDING_DEVICE")
    embedding_batch_size: int = Field(default=16, alias="EMBEDDING_BATCH_SIZE")
    embedding_backend: str = Field(default="sentence-transformers", alias="EMBEDDING_BACKEND")
    embedding_fallback_to_hash: bool = Field(default=True, alias="EMBEDDING_FALLBACK_TO_HASH")
    rag_chunk_size: int = Field(default=512, alias="RAG_CHUNK_SIZE")
    rag_chunk_overlap: int = Field(default=64, alias="RAG_CHUNK_OVERLAP")
    rag_top_k: int = Field(default=4, alias="RAG_TOP_K")
    chat_practice_push_enabled: bool = Field(default=False, alias="CHAT_PRACTICE_PUSH_ENABLED")
    # 分学科检索策略覆盖（JSON 字符串，深覆盖 rag_service.SUBJECT_RETRIEVAL_POLICIES；
    # 非法 JSON 时告警并回退内置表），如 '{"数学":{"question_bank_bonus":0}}'
    rag_subject_policies_json: str = Field(default="", alias="RAG_SUBJECT_POLICIES")

    # 本地话题决策模型（微调后的 Laya / bge-m3 分类头，scripts/topic_model/serve.py 提供）。
    # off=不调用；shadow=并行观察；accept_only=只允许模型放行；enforce=高/低置信直接定案，
    # 中间档与模型故障仍回退 LLM 分类。阈值须用离线评估结果校准，误拒比漏放代价更高。
    topic_contextual_followup_enabled: bool = Field(default=False, alias="TOPIC_CONTEXTUAL_FOLLOWUP_ENABLED")
    topic_model_mode: str = Field(default="off", alias="TOPIC_MODEL_MODE")
    topic_model_url: str = Field(default="", alias="TOPIC_MODEL_URL")
    topic_model_unix_socket: str = Field(default="", alias="TOPIC_MODEL_UNIX_SOCKET")
    topic_model_timeout_seconds: float = Field(default=0.3, alias="TOPIC_MODEL_TIMEOUT_SECONDS")
    topic_model_accept_threshold: float = Field(default=0.9, alias="TOPIC_MODEL_ACCEPT_THRESHOLD")
    topic_model_reject_threshold: float = Field(default=0.05, alias="TOPIC_MODEL_REJECT_THRESHOLD")
    topic_model_enforce_output: bool = Field(default=False, alias="TOPIC_MODEL_ENFORCE_OUTPUT")
    topic_contextual_model_url: str = Field(default="", alias="TOPIC_CONTEXTUAL_MODEL_URL")
    topic_contextual_model_unix_socket: str = Field(default="", alias="TOPIC_CONTEXTUAL_MODEL_UNIX_SOCKET")
    topic_contextual_model_accept_threshold: float = Field(
        default=0.5848, ge=0, le=1, alias="TOPIC_CONTEXTUAL_MODEL_ACCEPT_THRESHOLD"
    )

    default_school_name: str = Field(default="示例高中", alias="DEFAULT_SCHOOL_NAME")
    default_semester: str = Field(default="2025-2026-2", alias="DEFAULT_SEMESTER")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: str = Field(default="json", alias="LOG_FORMAT")

    @model_validator(mode="after")
    def validate_production_secrets(self):
        if self.app_env.lower() not in {"production", "prod"}:
            return self
        if len(self.jwt_secret_key.strip()) < 32 or self.jwt_secret_key in {"studyagent-dev-secret", "change-me"}:
            raise ValueError("Production requires an independent JWT_SECRET_KEY of at least 32 characters")
        if not self.data_encryption_key:
            raise ValueError("Production requires DATA_ENCRYPTION_KEY; retain it separately from database backups")
        if self.data_encryption_key == self.jwt_secret_key:
            raise ValueError("DATA_ENCRYPTION_KEY must be independent of JWT_SECRET_KEY")
        from cryptography.fernet import Fernet
        try:
            Fernet(self.data_encryption_key.encode("ascii"))
        except (ValueError, UnicodeError):
            raise ValueError("DATA_ENCRYPTION_KEY must be a valid Fernet key") from None
        if self.bootstrap_admin_password in {"StudyAgent123", "change-me", ""}:
            raise ValueError("Production requires a non-default BOOTSTRAP_ADMIN_PASSWORD")
        return self

    @property
    def sqlalchemy_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        if self.sqlite_path.startswith("sqlite"):
            return self.sqlite_path
        return f"sqlite:///{self.sqlite_path}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def trusted_proxy_cidr_list(self) -> list[str]:
        return [item.strip() for item in self.trusted_proxy_cidrs.split(",") if item.strip()]

    @property
    def upload_extension_list(self) -> list[str]:
        return [item.strip().lower() for item in self.allowed_upload_extensions.split(",") if item.strip()]

    @property
    def upload_mime_type_list(self) -> list[str]:
        return [item.strip().lower() for item in self.allowed_upload_mime_types.split(",") if item.strip()]

    @property
    def chat_image_mime_type_list(self) -> list[str]:
        return [item.strip().lower() for item in self.chat_allowed_image_mime_types.split(",") if item.strip()]

    @property
    def effective_chat_image_vision_timeout_seconds(self) -> int:
        if "chat_image_vision_timeout_seconds" in self.model_fields_set:
            return self.chat_image_vision_timeout_seconds
        if self.llm_vision_request_timeout_seconds is not None:
            return self.llm_vision_request_timeout_seconds
        return self.chat_image_vision_timeout_seconds

    def ensure_storage(self) -> None:
        base_paths = [
            self.sqlite_path,
            self.chromadb_path,
            self.upload_path,
            self.document_backup_path,
            self.task_artifact_path,
            self.chat_attachment_path,
            self.feedback_attachment_path,
        ]
        for path in base_paths:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True) if target.suffix else target.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_storage()
    return settings
