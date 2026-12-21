"""Administrator-managed chat model assignments."""

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import Settings
from backend.database import SessionLocal
from backend.models.system_config import SystemConfig

CHAT_ROUTING_KEY = "CHAT_MODEL_ASSIGNMENTS"
ORDERED_ROUTE_FIELDS = ("answer_fallback_keys", "image_keys", "topic_fallback_keys")


class ChatModelAssignments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Null preserves the legacy menu on installations without an explicit assignment.
    student_keys: list[str] | None = Field(default=None, max_length=100)
    topic_primary_key: str | None = Field(default=None, min_length=1, max_length=64)

    answer_fallback_keys: list[str] = Field(default_factory=list)
    image_keys: list[str] = Field(default_factory=list)
    topic_fallback_keys: list[str] = Field(default_factory=list)

    def effective_topic_primary(self, settings: Settings) -> str:
        if "topic_primary_key" in self.model_fields_set:
            return self.topic_primary_key or ""
        return settings.topic_classifier_primary_model_key.strip()

    def topic_keys(self, settings: Settings) -> tuple[str, ...]:
        return tuple(dict.fromkeys(filter(None, (self.effective_topic_primary(settings), *self.topic_fallback_keys))))

    def allows_student_model(self, key: str | None) -> bool:
        return self.student_keys is None or key in self.student_keys


def read_chat_assignments(db: Session) -> ChatModelAssignments:
    row = db.get(SystemConfig, CHAT_ROUTING_KEY)
    if row is None:
        return ChatModelAssignments()
    assignments = ChatModelAssignments.model_validate_json(row.value)
    if assignments.topic_primary_key is None and assignments.model_fields_set.isdisjoint(ORDERED_ROUTE_FIELDS):
        # Before ordered routes, null indicated the configured deployment default.
        assignments.model_fields_set.discard("topic_primary_key")
    return assignments


def load_chat_assignments() -> ChatModelAssignments:
    try:
        with SessionLocal() as db:
            return read_chat_assignments(db)
    except SQLAlchemyError:
        # Legacy deployments can run without the system configuration table.
        return ChatModelAssignments()
