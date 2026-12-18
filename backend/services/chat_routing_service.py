"""Model assignments that are independent of answer and vision routing."""

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import Settings
from backend.database import SessionLocal
from backend.models.system_config import SystemConfig

CHAT_ROUTING_KEY = "CHAT_MODEL_ASSIGNMENTS"


class ChatModelAssignments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Null preserves the legacy menu on installations without an explicit assignment.
    student_keys: list[str] | None = Field(default=None, max_length=100)
    topic_primary_key: str | None = Field(default=None, min_length=1, max_length=64)

    def topic_keys(self, settings: Settings) -> tuple[str, ...]:
        primary = self.topic_primary_key or settings.topic_classifier_primary_model_key.strip()
        fallback = settings.topic_classifier_fallback_model_key.strip()
        return tuple(dict.fromkeys(filter(None, (primary, fallback))))

    def allows_student_model(self, key: str | None) -> bool:
        return self.student_keys is None or key in self.student_keys


def read_chat_assignments(db: Session) -> ChatModelAssignments:
    row = db.get(SystemConfig, CHAT_ROUTING_KEY)
    return ChatModelAssignments.model_validate_json(row.value) if row else ChatModelAssignments()


def load_chat_assignments() -> ChatModelAssignments:
    try:
        with SessionLocal() as db:
            return read_chat_assignments(db)
    except SQLAlchemyError:
        # Legacy deployments can run without the system configuration table.
        return ChatModelAssignments()
