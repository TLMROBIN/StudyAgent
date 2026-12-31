from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any
from typing import Literal

from pydantic import AwareDatetime, BaseModel as PydanticBaseModel, ConfigDict, Field, computed_field, field_serializer, field_validator, model_validator

from backend.models.conversation import GuidanceStage, MessageRole
from backend.models.knowledge import DifficultyLevel, DocumentStatus, ResourceType
from backend.models.user import UserRole
from backend.subjects import SUBJECT_SET
from backend.time_utils import serialize_datetime_for_api
from backend.services.chat_permission_service import format_chat_ban_message
from backend.user_notice import CURRENT_USER_NOTICE_VERSION, needs_user_notice_acceptance


class BaseModel(PydanticBaseModel):
    @field_serializer("*", when_used="json", check_fields=False)
    def serialize_datetime_fields(self, value: Any) -> Any:
        if isinstance(value, datetime):
            return serialize_datetime_for_api(value)
        return value


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_seconds: int
    must_change_password: bool


class StudentLoginRequest(BaseModel):
    username: str
    password: str

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_student_no(cls, data: Any) -> Any:
        if not isinstance(data, Mapping) or "student_no" not in data:
            return data

        normalized = dict(data)
        if "username" not in normalized:
            normalized["username"] = normalized["student_no"]
        normalized.pop("student_no", None)
        return normalized


class StaffLoginRequest(BaseModel):
    username: str
    password: str


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class LocalLoginResponse(TokenResponse):
    """本机临时登录响应：在标准 TokenResponse 上附加 role，便于前端决定跳转目标。"""
    role: str


class LogoutRequest(BaseModel):
    refresh_token: str = ""


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=6, max_length=128)


class UserNoticeAcceptRequest(BaseModel):
    version: str = Field(min_length=1, max_length=32)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    full_name: str
    role: UserRole
    grade: int | None
    grade_label: str | None = None
    is_graduated: bool = False
    classroom_id: int | None
    classroom_name: str | None = None
    classroom_label: str | None = None
    must_change_password: bool
    is_active: bool
    chat_banned: bool = False
    chat_banned_until: datetime | None = None
    chat_ban_reason: str | None = None
    user_notice_accepted_version: str | None = None
    user_notice_accepted_at: datetime | None = None

    @computed_field
    @property
    def current_user_notice_version(self) -> str:
        return CURRENT_USER_NOTICE_VERSION

    @computed_field
    @property
    def must_accept_user_notice(self) -> bool:
        return needs_user_notice_acceptance(self.user_notice_accepted_version)

    @computed_field
    @property
    def chat_ban_message(self) -> str | None:
        if self.chat_banned and self.chat_banned_until is not None:
            return format_chat_ban_message(self.chat_banned_until)
        return None


class StudentChatBanWrite(BaseModel):
    until: AwareDatetime
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason", mode="before")
    @classmethod
    def strip_reason(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class ClassroomOptionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    grade: int
    name: str
    label: str


class UserCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=64)
    role: UserRole
    grade: int | None = Field(default=None, ge=1, le=3)
    is_graduated: bool = False
    classroom_name: str | None = Field(default=None, max_length=50)


class UserUpdate(BaseModel):
    full_name: str = Field(min_length=1, max_length=64)
    role: UserRole
    grade: int | None = Field(default=None, ge=1, le=3)
    is_graduated: bool = False
    classroom_name: str | None = Field(default=None, max_length=50)
    is_active: bool = True


class PasswordResetRequest(BaseModel):
    user_id: int


class ChatAttachmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attachment_id: str
    filename: str
    content_type: str
    url: str
    ocr_status: str | None = None


class KnowledgeAssetRead(BaseModel):
    asset_id: str
    filename: str
    content_type: str
    url: str
    title: str | None = None
    description: str | None = None


class MessageRead(BaseModel):
    hint_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    physics_resources: bool = Field(default=False, exclude_if=lambda value: not value)
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: MessageRole
    content: str
    delivery_status: str = "completed"
    failure_reason: str | None = None
    attachment: ChatAttachmentRead | None = None
    assets: list[KnowledgeAssetRead] = Field(default_factory=list)
    suggested_replies: list[str] = Field(default_factory=list)
    turn_index: int
    guidance_stage: GuidanceStage
    llm_model_key: str | None = None
    agent_role_snapshot: dict[str, Any] | None = None
    created_at: datetime

    @field_validator("suggested_replies", mode="before")
    @classmethod
    def normalize_suggested_replies(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]


class IncentiveGrantRead(BaseModel):
    points_awarded: int = 0
    awarded_events: list[str] = Field(default_factory=list)
    new_badges: list[str] = Field(default_factory=list)
    level_up: int | None = None
    level: int = 1
    total_points: int = 0
    streak: int = 0


class ConversationSummaryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    subject: str
    topic: str
    guidance_stage: GuidanceStage
    resolved: bool
    duration_seconds: int
    created_at: datetime
    is_archived: bool = False
    is_pinned: bool = False
    last_message_at: datetime | None = None


class ConversationRead(ConversationSummaryRead):
    messages: list[MessageRead] = []
    incentive: IncentiveGrantRead | None = None
    has_integration_context: bool = Field(default=False, exclude_if=lambda value: not value)
    teach_back: "TeachBackSummary | None" = Field(default=None, exclude_if=lambda value: value is None)


class ConversationArchiveMessageRead(BaseModel):
    id: int
    role: MessageRole
    content: str
    turn_index: int
    guidance_stage: GuidanceStage
    llm_model_key: str | None = None
    agent_role_snapshot: dict[str, Any] | None = None
    created_at: datetime


class ConversationArchiveRead(BaseModel):
    id: int
    student_id: int
    student_name: str
    student_username: str
    student_grade: int | None = None
    grade_label: str | None = None
    classroom_name: str | None = None
    classroom_label: str | None = None
    subject: str
    topic: str
    guidance_stage: GuidanceStage
    resolved: bool
    duration_seconds: int
    deleted_by_student: bool
    deleted_by_student_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    messages: list[ConversationArchiveMessageRead] = []


class ConversationArchiveListRead(BaseModel):
    items: list[ConversationArchiveRead]
    total: int
    page: int
    page_size: int


CHAT_MESSAGE_MAX_LENGTH = 6000


class QuestionInputOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assistant_message_id: int = Field(strict=True, gt=0, le=2**63 - 1)
    option_index: int = Field(strict=True, ge=0, le=31)


class ChatRequest(BaseModel):
    subject: str = Field(max_length=16)
    message: str = Field(default="", max_length=CHAT_MESSAGE_MAX_LENGTH)
    conversation_id: int | None = None
    edit_message_id: int | None = Field(default=None, gt=0)
    # 额度预留 key 由 user_id + request_id 组成，落库列宽 128，这里限制长度防止溢出
    request_id: str | None = Field(default=None, max_length=64)
    retry_of: str | None = Field(default=None, min_length=1, max_length=64)
    retry_without_role: bool = Field(default=False, exclude_if=lambda value: not value)
    retry_image_message_id: int | None = Field(default=None, gt=0)
    llm_model: str | None = Field(default=None, max_length=64)
    deep_reasoning: bool = False
    role_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    explicit_model: bool = False
    question_input_origin: QuestionInputOrigin | None = None


class ChatRetryCheck(BaseModel):
    conversation_id: int = Field(gt=0)
    message: str = Field(default="", max_length=CHAT_MESSAGE_MAX_LENGTH)
    image_message_id: int | None = Field(default=None, gt=0)


TeachBackTarget = Literal["reason", "relation", "diagram"]
TeachBackMode = Literal["ordinary", "listening", "checking", "waiting"]


class TeachBackTurnRead(BaseModel):
    request_id: str
    episode_id: str
    anchor_message_id: int
    target: TeachBackTarget
    message: str
    content: str
    status: Literal["completed", "unsettled"] = "completed"
    explained: bool = False


class TeachBackSummary(BaseModel):
    conversation_id: int
    available: bool
    version: int
    mode: TeachBackMode
    allowed_targets: list[TeachBackTarget]
    allowed_model_keys: list[str]
    latest_anchor_message_id: int | None
    episode_id: str | None
    anchor_message_id: int | None
    task_start_message_id: int | None
    task_image_message_id: int | None = None
    target: TeachBackTarget | None
    pending: bool
    pending_request_id: str | None
    pending_status: Literal["running", "unsettled"] | None = None
    turns: list[TeachBackTurnRead]


class TeachBackStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start"]
    expected_version: int = Field(ge=0)
    anchor_message_id: int = Field(gt=0)
    target: TeachBackTarget


class TeachBackExit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["exit"]
    expected_version: int = Field(ge=0)
    episode_id: str = Field(min_length=1, max_length=32)
    reason: str | None = Field(default=None, max_length=32)


class TeachBackSend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    episode_id: str = Field(min_length=1, max_length=32)
    expected_version: int = Field(ge=0)
    request_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9._:-]+$")
    message: str = Field(min_length=1, max_length=CHAT_MESSAGE_MAX_LENGTH)
    llm_model: str = Field(min_length=1, max_length=64)
    explicit_model: bool = False
    deep_reasoning: bool = False
    retry_of: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9._:-]+$")


class TeachBackRetryCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["teach_back"]
    conversation_id: int = Field(gt=0)
    episode_id: str = Field(min_length=1, max_length=32)
    expected_version: int = Field(ge=0)
    message: str = Field(min_length=1, max_length=CHAT_MESSAGE_MAX_LENGTH)
    llm_model: str | None = Field(default=None, min_length=1, max_length=64)
    explicit_model: bool | None = None
    deep_reasoning: bool | None = None


class ChatModelQuotaRead(BaseModel):
    daily_request_limit: int | None = None
    remaining_requests: int | None = None
    daily_token_limit: int | None = None
    remaining_tokens: int | None = None
    quota_exhausted: bool = False
    message: str = ""


class ChatModelOptionRead(BaseModel):
    key: str
    name: str
    description: str
    supports_deep_reasoning: bool = False
    reasoning_defaults_to_low: bool = False
    billing_mode: Literal["request_count", "token_usage", "free_local"] = "request_count"
    quota: ChatModelQuotaRead = Field(default_factory=ChatModelQuotaRead)


class ChatModelStatusRead(BaseModel):
    key: str
    status: Literal["available", "unavailable", "unknown"]
    message: str = ""
    explicit_status: Literal["available", "unavailable", "unknown"] | None = None


class EnabledSubjectsWrite(BaseModel):
    enabled_subjects: list[str] = Field(max_length=len(SUBJECT_SET))

    @field_validator("enabled_subjects")
    @classmethod
    def validate_subjects(cls, subjects: list[str]) -> list[str]:
        if len(set(subjects)) != len(subjects) or not set(subjects) <= SUBJECT_SET:
            raise ValueError("学科必须来自支持列表，且不能重复")
        return subjects


class EnabledSubjectsRead(EnabledSubjectsWrite):
    available_subjects: list[str]


class ChatSubjectOptionRead(BaseModel):
    name: str
    knowledge_base_available: bool = False
    question_bank_available: bool = False


class QuestionRecommendationRequest(BaseModel):
    subject: str
    recommendation_mode: Literal["context", "keyword"] = "keyword"
    question: str | None = Field(default=None, max_length=500)
    conversation_id: int | None = None
    limit: int = Field(default=3, ge=1, le=3)
    student_grade: int | None = Field(default=None, ge=1, le=3)
    include_solutions: bool = False
    difficulty_preference: Literal["basic", "standard", "advanced"] = "basic"

    @model_validator(mode="after")
    def validate_seed(self) -> "QuestionRecommendationRequest":
        self.question = (self.question or "").strip() or None
        if self.recommendation_mode == "keyword":
            if not self.question or len(self.question) < 2:
                raise ValueError("Keyword query must contain at least 2 characters")
            return self
        if self.conversation_id is None:
            raise ValueError("Conversation id is required for context recommendations")
        return self


class ArchiveConversationRequest(BaseModel):
    is_archived: bool


class PinConversationRequest(BaseModel):
    is_pinned: bool


class ResolveConversationRequest(BaseModel):
    resolved: bool = True
    reflection: str | None = Field(default=None, min_length=20, max_length=500)

    @field_validator("reflection")
    @classmethod
    def normalize_reflection(cls, value: str | None) -> str | None:
        normalized = (value or "").strip()
        return normalized or None


class KnowledgeDocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    subject: str
    filename: str
    mime_type: str
    size_bytes: int
    resource_type: str
    grade: int | None = None
    chapter: str | None = None
    section: str | None = None
    difficulty: str | None = None
    tags: list[str] = Field(default_factory=list)
    status: DocumentStatus
    has_active_task: bool = False
    error_message: str | None
    created_at: datetime
    chunk_total: int = 0
    question_chunk_count: int = 0
    answer_count: int = 0
    explanation_count: int = 0
    image_count: int = 0
    split_mode: str = "按段落切分"
    count_mismatch: bool = False
    count_mismatch_kind: str = "aligned"


class KnowledgeDocumentUpdate(BaseModel):
    resource_type: ResourceType = ResourceType.KNOWLEDGE_NOTE
    grade: int | None = Field(default=None, ge=1, le=3)
    chapter: str | None = Field(default=None, max_length=255)
    section: str | None = Field(default=None, max_length=255)
    difficulty: DifficultyLevel | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)


class KnowledgeDocumentBulkUpdate(BaseModel):
    document_ids: list[int] = Field(min_length=1, max_length=200)
    resource_type: ResourceType | None = None
    grade: int | None = Field(default=None, ge=1, le=3)
    chapter: str | None = Field(default=None, max_length=255)
    section: str | None = Field(default=None, max_length=255)
    difficulty: DifficultyLevel | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class KnowledgeStructureOptionRead(BaseModel):
    chapter: str
    sections: list[str] = Field(default_factory=list)


class KnowledgeChunkRead(BaseModel):
    id: int
    document_id: int
    chunk_index: int
    content: str
    subject: str
    resource_type: str
    grade: int | None = None
    chapter: str | None = None
    section: str | None = None
    difficulty: str | None = None
    tags: list[str] = Field(default_factory=list)
    chunk_kind: str | None = None
    question_number: str | None = None
    question_text: str | None = None
    answer_text: str | None = None
    explanation_text: str | None = None
    is_disabled: bool = False
    contains_images: bool = False
    image_count: int = 0
    assets: list[KnowledgeAssetRead] = Field(default_factory=list)


class KnowledgeQuestionRead(BaseModel):
    id: int
    document_id: int
    document_filename: str | None = None
    subject: str
    resource_type: str
    grade: int | None = None
    chapter: str | None = None
    section: str | None = None
    difficulty: str | None = None
    tags: list[str] = Field(default_factory=list)
    question_number: str | None = None
    question_text: str
    is_disabled: bool = False
    contains_images: bool = False
    image_count: int = 0
    assets: list[KnowledgeAssetRead] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class KnowledgeQuestionUpdate(BaseModel):
    chapter: str | None = Field(default=None, max_length=255)
    section: str | None = Field(default=None, max_length=255)
    difficulty: DifficultyLevel | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)


class PaginatedKnowledgeQuestionRead(BaseModel):
    items: list[KnowledgeQuestionRead]
    page: int
    page_size: int
    total: int


class QuestionRecommendationRead(BaseModel):
    chunk_id: int
    document_id: int
    document_filename: str | None = None
    subject: str
    resource_type: str
    grade: int | None = None
    chapter: str | None = None
    section: str | None = None
    difficulty: str | None = None
    question_number: str | None = None
    question_text: str
    contains_images: bool = False
    image_count: int = 0
    assets: list[KnowledgeAssetRead] = Field(default_factory=list)
    answer_text: str | None = None
    explanation_text: str | None = None


class ImportTaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: int
    celery_task_id: str | None
    progress: int
    status: DocumentStatus
    error_message: str | None
    status_message: str
    document_filename: str | None = None
    document_subject: str | None = None
    created_at: datetime
    updated_at: datetime


class StatusSummaryRead(BaseModel):
    total: int = 0
    active: int = 0
    failed: int = 0
    completed: int = 0
    cancelled: int = 0


class PaginatedImportTaskRead(BaseModel):
    items: list[ImportTaskRead]
    page: int
    page_size: int
    total: int
    summary: StatusSummaryRead


class PaginatedKnowledgeDocumentRead(BaseModel):
    items: list[KnowledgeDocumentRead]
    page: int
    page_size: int
    total: int
    summary: StatusSummaryRead


class AgentConfigCreate(BaseModel):
    system_prompt: str
    guidance_params: dict[str, Any] = Field(default_factory=dict)
    subject_prompts: dict[str, Any] = Field(default_factory=dict)
    filter_rules: dict[str, Any] = Field(default_factory=dict)


class AgentConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    version: int
    system_prompt: str
    guidance_params: dict[str, Any]
    subject_prompts: dict[str, Any]
    filter_rules: dict[str, Any]
    is_active: bool
    created_at: datetime


AgentRoleTone = Literal["warm", "rigorous", "humorous", "calm", "poetic"]
AgentRoleExplanationPace = Literal[
    "concise_steps",
    "guided_questions",
    "intuition_then_concept",
    "example_then_summary",
]
AgentRoleAnalogyStyle = Literal[
    "daily_life",
    "experiment",
    "thought_experiment",
    "literary_imagery",
    "historical_context",
    "minimal",
]
AgentRoleFormality = Literal["conversational", "natural", "formal"]
AgentRoleSentenceLength = Literal["short", "medium", "varied"]
AgentRoleTrait = Literal[
    "simple_analogies",
    "student_restate",
    "evidence_first",
    "thought_experiments",
    "literary_imagery",
    "concise_language",
    "gentle_humor",
]
AgentRoleKind = Literal["general", "historical", "anime_original", "anime", "teacher_sim"]
AgentRoleMoment = Literal["stuck", "partial_win", "misconception", "answer_seeking", "aha_moment"]
RolePhrase = Annotated[str, Field(min_length=1, max_length=20)]
RoleClassroomId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
TEACHER_ROLE_DISCLOSURE = "AI 风格模拟 · 非老师本人回复"


class TeacherRoleMeta(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    teacher_user_id: RoleClassroomId | None = None
    target_classroom_ids: list[RoleClassroomId] = Field(default_factory=list)
    consent_confirmed: bool = False
    consent_note: str | None = Field(default=None, max_length=80)


class AgentRoleStyleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style_key: Literal[
        "warm_partner_v2", "stoic_sharp_v2", "feynman_inspired_v2", "blazing_senpai_v2",
    ] | None = None
    tone: AgentRoleTone = "warm"
    explanation_pace: AgentRoleExplanationPace = "guided_questions"
    analogy_style: AgentRoleAnalogyStyle = "daily_life"
    formality: AgentRoleFormality = "natural"
    sentence_length: AgentRoleSentenceLength = "medium"
    traits: list[AgentRoleTrait] = Field(default_factory=list, max_length=3)
    kind: AgentRoleKind | None = None
    tags: list[Annotated[str, Field(min_length=1, max_length=10)]] | None = Field(default=None, max_length=2)
    sample_utterance: str | None = Field(default=None, max_length=80)
    disclosure: str | None = Field(default=None, max_length=40)
    persona_voice: str | None = Field(default=None, max_length=120)
    knowledge_lens: str | None = Field(default=None, max_length=140)
    catchphrases: list[RolePhrase] | None = Field(default=None, max_length=3)
    rolex_moments: dict[AgentRoleMoment, Annotated[str, Field(max_length=80)]] | None = None
    praise_mode: Literal["warm_process", "balanced", "sparse_sharp"] | None = None
    forbidden_habits: str | None = Field(default=None, max_length=80)
    teacher_meta: TeacherRoleMeta | None = None

    @model_validator(mode="after")
    def validate_teacher_metadata(self):
        if self.kind == "teacher_sim":
            self.disclosure = TEACHER_ROLE_DISCLOSURE
        elif self.teacher_meta is not None:
            raise ValueError("teacher_meta requires kind=teacher_sim")
        return self

    @field_validator("traits")
    @classmethod
    def validate_unique_traits(cls, value: list[AgentRoleTrait]) -> list[AgentRoleTrait]:
        if len(value) != len(set(value)):
            raise ValueError("traits must be unique")
        return value


class AgentRoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")
    display_name: str = Field(min_length=1, max_length=64)
    emoji: str | None = Field(default=None, max_length=16)
    description: str = Field(default="", max_length=255)
    subjects: list[str] | None = None
    sort_order: int = Field(default=0, ge=-10000, le=10000)
    style_config: AgentRoleStyleConfig = Field(default_factory=AgentRoleStyleConfig)

    @field_validator("name", "display_name", "emoji", "description", mode="before")
    @classmethod
    def strip_text_fields(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("subjects")
    @classmethod
    def validate_subjects(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = list(dict.fromkeys(subject.strip() for subject in value if subject.strip()))
        unsupported = sorted(set(normalized) - SUBJECT_SET)
        if unsupported:
            raise ValueError(f"unsupported subjects: {', '.join(unsupported)}")
        return normalized or None


class AgentRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=64)
    emoji: str | None = Field(default=None, max_length=16)
    description: str = Field(default="", max_length=255)
    subjects: list[str] | None = None
    sort_order: int = Field(default=0, ge=-10000, le=10000)
    style_config: AgentRoleStyleConfig

    @field_validator("display_name", "emoji", "description", mode="before")
    @classmethod
    def strip_text_fields(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("subjects")
    @classmethod
    def validate_subjects(cls, value: list[str] | None) -> list[str] | None:
        return AgentRoleCreate.validate_subjects(value)


class AgentRoleEnabledUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_enabled: bool


class AgentRoleRevisionRead(BaseModel):
    id: int
    revision: int
    style_config: AgentRoleStyleConfig
    renderer_version: str
    content_hash: str
    created_at: datetime


class AgentRolePublicMetadata(BaseModel):
    kind: AgentRoleKind | None = None
    tags: list[str] | None = None
    sample_utterance: str | None = None
    disclosure: str | None = None


class AgentRoleRead(AgentRolePublicMetadata):
    id: int
    name: str
    display_name: str
    emoji: str | None = None
    description: str
    subjects: list[str] | None = None
    current_revision_id: int
    is_enabled: bool
    sort_order: int
    current_revision: AgentRoleRevisionRead
    created_at: datetime
    updated_at: datetime


class AgentRolePublicRead(AgentRolePublicMetadata):
    id: int
    name: str
    display_name: str
    emoji: str | None = None
    description: str
    subjects: list[str] | None = None


class AgentRoleImportResult(BaseModel):
    created: int
    skipped: int


class AgentRolePilotScope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool = False
    subjects: list[str] = Field(default_factory=lambda: ["物理"], max_length=len(SUBJECT_SET))
    scope: Literal["all", "classrooms"] = "all"
    classroom_ids: list[int] = Field(default_factory=list)
    approved_revision_ids: list[int] = Field(default_factory=list)
    allow_teacher_roles: bool = False

    @field_validator("subjects")
    @classmethod
    def validate_pilot_subjects(cls, value: list[str]) -> list[str]:
        if value not in ([], ["物理"]):
            raise ValueError("role pilot supports only 物理")
        return value

    @field_validator("classroom_ids", "approved_revision_ids")
    @classmethod
    def validate_pilot_ids(cls, value: list[int]) -> list[int]:
        if any(not 0 < item <= 2**63 - 1 for item in value) or len(set(value)) != len(value):
            raise ValueError("invalid or duplicate IDs")
        return value


class AgentRolePilotConfig(AgentRolePilotScope):
    revision: int = Field(default=0, ge=0)


class AgentRolePilotUpdate(AgentRolePilotScope):
    expected_revision: int = Field(ge=0)


class AgentRolePilotClassroom(BaseModel):
    id: int
    grade: int
    name: str


class AgentRolePilotRevision(AgentRolePublicRead):
    revision_id: int
    revision: int
    renderer_version: str


class AgentRolePilotRead(AgentRolePilotConfig):
    classrooms: list[AgentRolePilotClassroom]
    enabled_revisions: list[AgentRolePilotRevision]


class AgentRoleTeacherInterview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")
    display_name: str = Field(min_length=1, max_length=64)
    emoji: str = Field(default="📋", max_length=16)
    subjects: list[str] = Field(default_factory=lambda: ["物理"])
    teacher_user_id: RoleClassroomId | None = None
    target_classroom_ids: list[RoleClassroomId] = Field(default_factory=list)
    opening_catchphrases: list[RolePhrase] = Field(min_length=1, max_length=3)
    praise_phrases: list[RolePhrase] = Field(min_length=1, max_length=2)
    correction_phrases: list[RolePhrase] = Field(min_length=1, max_length=2)
    board_workflow: str = Field(min_length=1, max_length=140)
    forbidden_expressions: str | None = Field(default=None, max_length=80)
    consent_confirmed: bool = False
    save_as_draft: bool = False


class AgentRoleTeacherDistillRead(BaseModel):
    compiled_style_config: AgentRoleStyleConfig
    rendered_prompt: str
    rendered_chars: int
    previews: dict[AgentRoleMoment, str]
    draft: AgentRoleRead | None = None


class NotificationWrite(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=20000)


class NotificationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    content: str
    is_archived: bool
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None


class FeedbackCreate(BaseModel):
    content: str = Field(min_length=1, max_length=1000)


class FeedbackReplyUpdate(BaseModel):
    reply_content: str = Field(min_length=1, max_length=1000)


class FeedbackBanWrite(BaseModel):
    reason: str | None = Field(default=None, max_length=255)


class FeedbackAttachmentRead(BaseModel):
    asset_id: str
    attachment_id: str
    filename: str
    content_type: str
    url: str
    size_bytes: int


class StudentFeedbackRead(BaseModel):
    id: int
    content: str
    attachments: list[FeedbackAttachmentRead] = Field(default_factory=list)
    reply_content: str | None = None
    replied_by_name: str | None = None
    replied_at: datetime | None = None
    student_unread: bool = False
    created_at: datetime
    updated_at: datetime


class StudentFeedbackListRead(BaseModel):
    items: list[StudentFeedbackRead]
    daily_limit: int
    daily_remaining: int
    feedback_banned: bool
    unread_reply_count: int = 0


class AdminFeedbackRead(StudentFeedbackRead):
    student_id: int
    student_name: str
    student_username: str
    submitter_role: UserRole | None = None
    student_grade: int | None = None
    grade_label: str | None = None
    classroom_name: str | None = None
    classroom_label: str | None = None
    student_feedback_banned: bool = False
    is_archived: bool = False
    archived_at: datetime | None = None


class FeedbackBanRead(BaseModel):
    student_id: int
    is_banned: bool
    reason: str | None = None
    banned_at: datetime | None = None


class FeedbackUnreadSummaryRead(BaseModel):
    unread_feedback_replies: int = 0
    unread_release_notes: int = 0
    has_unread: bool = False


class ReleaseNoteWrite(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=5000)
    is_published: bool = True


class ReleaseNoteRead(BaseModel):
    id: int
    title: str
    content: str
    is_published: bool
    is_read: bool = False
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ReleaseNoteListRead(BaseModel):
    items: list[ReleaseNoteRead]
    unread_count: int = 0


class LLMProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=255)
    api_key: str = Field(min_length=1, max_length=512)
    model: str = Field(min_length=1, max_length=128)


class LLMProviderUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=255)
    api_key: str | None = Field(default=None, max_length=512)
    model: str = Field(min_length=1, max_length=128)


class LLMProviderSelectionUpdate(BaseModel):
    active_provider_id: int
    fallback_provider_id: int | None = None


class LLMProviderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    base_url: str
    model: str
    has_api_key: bool
    is_active: bool
    is_fallback: bool
    created_at: datetime


class LLMProviderAccountCreate(BaseModel):
    provider_name: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=255)
    api_key: str = Field(min_length=1, max_length=512)
    account_billing_type: Literal["token_plan", "pay_as_you_go", "local"]
    is_enabled: bool = True


class LLMProviderAccountUpdate(BaseModel):
    provider_name: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=255)
    api_key: str | None = Field(default=None, max_length=512)
    account_billing_type: Literal["token_plan", "pay_as_you_go", "local"]
    is_enabled: bool = True


class LLMProviderAccountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider_name: str
    display_name: str
    base_url: str
    account_billing_type: Literal["token_plan", "pay_as_you_go", "local"]
    is_enabled: bool
    has_api_key: bool
    created_at: datetime


class LLMQuotaPolicyWrite(BaseModel):
    billing_mode: Literal["request_count", "token_usage", "free_local"]
    user_daily_request_limit: int | None = Field(default=None, ge=1)
    user_daily_token_limit: int | None = Field(default=None, ge=1)
    school_daily_request_limit: int | None = Field(default=None, ge=1)
    school_daily_token_limit: int | None = Field(default=None, ge=1)
    provider_rolling_5h_request_limit: int | None = Field(default=None, ge=1)
    provider_weekly_request_limit: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    count_cache_hit: bool = False
    fail_closed_on_store_error: bool = True

    @model_validator(mode="after")
    def validate_limits(self) -> "LLMQuotaPolicyWrite":
        if self.billing_mode == "request_count" and not self.user_daily_request_limit:
            raise ValueError("request_count policy requires user_daily_request_limit")
        if self.billing_mode == "token_usage":
            if not self.user_daily_token_limit:
                raise ValueError("token_usage policy requires user_daily_token_limit")
            if not self.max_completion_tokens:
                raise ValueError("token_usage policy requires max_completion_tokens")
        return self


class LLMQuotaPolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    billing_mode: Literal["request_count", "token_usage", "free_local"]
    user_daily_request_limit: int | None = None
    user_daily_token_limit: int | None = None
    school_daily_request_limit: int | None = None
    school_daily_token_limit: int | None = None
    provider_rolling_5h_request_limit: int | None = None
    provider_weekly_request_limit: int | None = None
    max_completion_tokens: int | None = None
    count_cache_hit: bool
    fail_closed_on_store_error: bool


LLM_MODEL_KEY_PATTERN = r"^[a-z0-9_-]+$"


class LLMModelConfigCreate(BaseModel):
    model_key: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=255)
    provider_account_id: int
    provider_model: str = Field(min_length=1, max_length=128)
    capability_text: bool = True
    capability_vision: bool = False
    vision_understanding_priority: bool = False
    is_enabled: bool = True
    is_primary: bool = False
    is_fallback: bool = False
    sort_order: int = 100
    quota_policy: LLMQuotaPolicyWrite


class LLMModelConfigUpdate(LLMModelConfigCreate):
    pass


class LLMModelConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    model_key: str
    display_name: str
    description: str
    provider_account_id: int
    provider_model: str
    capability_text: bool
    capability_vision: bool
    vision_understanding_priority: bool
    is_enabled: bool
    is_primary: bool
    is_fallback: bool
    sort_order: int
    quota_policy: LLMQuotaPolicyRead
    created_at: datetime


class LLMProviderModelSelectionUpdate(BaseModel):
    primary_model_id: int
    fallback_model_id: int | None = None


class LLMUsageSummaryRead(BaseModel):
    model_key: str
    billing_mode: str
    request_count: int = 0
    total_tokens: int = 0


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_id: int | None
    actor_name: str | None = None
    action: str
    target_type: str
    target_id: str | None
    result: str
    ip_address: str | None
    detail: dict[str, Any]
    created_at: datetime


class SubjectStat(BaseModel):
    subject: str
    count: int


class UsageTrendSeries(BaseModel):
    name: str
    subject: str | None = None
    data: list[int]


class UsageTrend(BaseModel):
    granularity: str
    start_date: str
    end_date: str
    labels: list[str]
    available_subjects: list[str]
    series: list[UsageTrendSeries]


class ClassroomStat(BaseModel):
    classroom_label: str
    grade: int | None = None
    classroom_name: str | None = None
    student_count: int
    total_conversations: int
    resolved_rate: float
    average_turns: float


class StudentPortrait(BaseModel):
    student_id: int
    student_name: str
    login_account: str | None = None
    classroom_label: str | None = None
    total_conversations: int
    resolved_rate: float
    focus_subject: str | None = None
    fallback_ratio: float
    last_active_at: datetime | None = None


class StatsOverview(BaseModel):
    total_questions: int
    resolved_rate: float
    average_turns: float
    by_subject: list[SubjectStat]
    has_assigned_classrooms: bool | None = None


class StudentProfile(BaseModel):
    student_id: int
    total_conversations: int
    resolved_rate: float
    subject_breakdown: list[SubjectStat]
    focus_subject: str | None = None
    fallback_ratio: float = 0.0
    last_active_at: datetime | None = None
    physics_error_profile: dict[str, Any] = Field(default_factory=dict)


class UserImportIssue(BaseModel):
    row_number: int
    full_name: str | None = None
    login_account: str | None = None
    reason: str


class UserImportResult(BaseModel):
    rows: int
    created: int
    skipped_existing: int
    invalid: int
    issues: list[UserImportIssue] = []


class IncentiveSummaryRead(BaseModel):
    total_points: int = 0
    level: int = 1
    next_level_points: int | None = None
    current_streak_days: int = 0
    longest_streak_days: int = 0
    badges: list[str] = Field(default_factory=list)
    counters: dict[str, Any] = Field(default_factory=dict)
    has_unread_praise: bool = False


class IncentiveDailyPointRead(BaseModel):
    date: str
    points: int


class IncentiveReportRead(BaseModel):
    period: Literal["week", "month"]
    event_counts: dict[str, int] = Field(default_factory=dict)
    subject_points: dict[str, int] = Field(default_factory=dict)
    daily_points: list[IncentiveDailyPointRead] = Field(default_factory=list)
    followup_rate: float = 0.0
    early_resolve_rate: float = 0.0
    narrative: str


class IncentivePraiseCreate(BaseModel):
    student_id: int = Field(gt=0)
    content: str = Field(min_length=5, max_length=240)

    @field_validator("content")
    @classmethod
    def normalize_praise_content(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 5:
            raise ValueError("Praise must contain at least 5 characters")
        return normalized


class IncentivePraiseRead(BaseModel):
    id: int
    content: str
    teacher_name: str
    points: int
    created_at: datetime


class TeacherIncentivePortraitRead(BaseModel):
    student_id: int
    student_name: str
    classroom_label: str | None = None
    total_points: int = 0
    level: int = 1
    current_streak_days: int = 0
    weekly_learning_days: int = 0
    weekly_followups: int = 0
    quality_resolves: int = 0
    last_praise_at: datetime | None = None


class IncentiveReflectionRead(BaseModel):
    id: int
    conversation_id: int | None = None
    subject: str | None = None
    reflection: str
    created_at: datetime


class IncentiveReflectionPage(BaseModel):
    student_id: int
    student_name: str
    items: list[IncentiveReflectionRead] = Field(default_factory=list)
    total: int
    page: int
    page_size: int
