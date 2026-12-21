import logging
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.config import get_settings
from backend.services.metrics_service import db_pool_connection_hold_seconds, db_pool_connections_checked_out


class Base(DeclarativeBase):
    pass


settings = get_settings()
logger = logging.getLogger(__name__)

# Pool sizing rationale (2026-06-11):
#   * 远端后端曾出现 `QueuePool limit of size 5 overflow 10 reached` 雪崩，
#     平板/前端的轮询一上来就把默认池打满，业务接口 30s 超时。
#   * 这里是后端唯一一处 create_engine，调整后全栈受益。
#   * SQLite 与 Postgres 同源代码：SQLite 不需要连接池（单文件 + 文件锁），
#     显式给一个足够大的池即可避免误报；Postgres 会按真实 max_connections 限流。
#   * pool_pre_ping=True：处理 DB 端 idle timeout（Postgres 场景下重要）。
#   * pool_recycle=1800：定期回收，避免长连接被中间网络设备掐掉。
engine = create_engine(
    settings.sqlalchemy_database_url,
    connect_args={"check_same_thread": False} if settings.sqlalchemy_database_url.startswith("sqlite") else {},
    future=True,
    pool_size=20,
    max_overflow=30,
    pool_pre_ping=True,
    pool_recycle=1800,
    hide_parameters=True,
)

SQLITE_BUSY_TIMEOUT_MS = 5000
_pool_scope = ContextVar("db_pool_scope", default="other")


@contextmanager
def db_pool_scope(scope: str) -> Generator[None, None, None]:
    token = _pool_scope.set(scope)
    try:
        yield
    finally:
        _pool_scope.reset(token)


@event.listens_for(engine.pool, "checkout")
def _observe_pool_checkout(_connection, record, _proxy) -> None:
    scope = _pool_scope.get()
    record.record_info["studyagent_checkout"] = (scope, monotonic())
    db_pool_connections_checked_out.labels(scope=scope).inc()


@event.listens_for(engine.pool, "checkin")
@event.listens_for(engine.pool, "detach")
def _observe_pool_return(_connection, record) -> None:
    checkout = record.record_info.pop("studyagent_checkout", None)
    if checkout is not None:
        scope, started = checkout
        db_pool_connections_checked_out.labels(scope=scope).dec()
        db_pool_connection_hold_seconds.labels(scope=scope).observe(monotonic() - started)


def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    # 生产仍跑 SQLite：WAL 让读不再被写阻塞（导入、激励结算等写操作期间历史照常加载）；
    # busy_timeout 让并发写排队等待，而不是立刻抛 "database is locked"。
    # WAL 模式下未 checkpoint 的数据在 -wal 文件里：备份请用 sqlite3 backup API，别直接拷 .db。
    cursor = dbapi_connection.cursor()
    try:
        # 先设 busy_timeout，切 WAL 时若别的连接（如 worker）正持锁会等待而不是立即失败。
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError as exc:
            # WAL 是持久化到库文件的，切换失败只影响并发性能，不能因此拒绝建立连接。
            logger.warning("sqlite_wal_switch_failed error=%s", exc)
    finally:
        cursor.close()


if engine.dialect.name == "sqlite" and engine.url.database not in {None, "", ":memory:"}:
    event.listen(engine, "connect", _configure_sqlite_connection)

SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False, class_=Session)


def apply_runtime_schema_updates() -> None:
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    statements: list[str] = []
    planned_new_tables: set[str] = set()

    def index_missing(table_name: str, index_name: str) -> bool:
        if table_name not in table_names:
            return False
        if table_name in planned_new_tables:
            return True
        return index_name not in {index["name"] for index in inspector.get_indexes(table_name)}

    if "student_feedback" in table_names and "student_feedback_read_states" not in table_names:
        statements.append(
            """
            CREATE TABLE student_feedback_read_states (
                id INTEGER NOT NULL PRIMARY KEY,
                student_id INTEGER NOT NULL,
                feedback_id INTEGER NOT NULL,
                read_at DATETIME NOT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT uq_student_feedback_read_states_student_feedback UNIQUE (student_id, feedback_id),
                FOREIGN KEY(feedback_id) REFERENCES student_feedback (id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )
        table_names.add("student_feedback_read_states")
        planned_new_tables.add("student_feedback_read_states")

    if "student_feedback" in table_names and "student_feedback_attachments" not in table_names:
        statements.append(
            """
            CREATE TABLE student_feedback_attachments (
                id INTEGER NOT NULL PRIMARY KEY,
                feedback_id INTEGER NOT NULL,
                student_id INTEGER NOT NULL,
                storage_key VARCHAR(500) NOT NULL,
                original_filename VARCHAR(255) NOT NULL,
                mime_type VARCHAR(100) NOT NULL,
                file_size INTEGER NOT NULL,
                sha256 VARCHAR(64) NOT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(feedback_id) REFERENCES student_feedback (id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )
        table_names.add("student_feedback_attachments")
        planned_new_tables.add("student_feedback_attachments")

    if "release_notes" not in table_names:
        statements.append(
            """
            CREATE TABLE release_notes (
                id INTEGER NOT NULL PRIMARY KEY,
                title VARCHAR(120) NOT NULL,
                content TEXT NOT NULL,
                is_published BOOLEAN NOT NULL,
                published_at DATETIME,
                created_by INTEGER,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL
            )
            """
        )
        table_names.add("release_notes")
        planned_new_tables.add("release_notes")

    if "agent_roles" not in table_names:
        statements.append(
            """
            CREATE TABLE agent_roles (
                id INTEGER NOT NULL PRIMARY KEY,
                name VARCHAR(64) NOT NULL UNIQUE,
                display_name VARCHAR(64) NOT NULL,
                emoji VARCHAR(16),
                description VARCHAR(255) NOT NULL DEFAULT '',
                subjects JSON,
                current_revision_id INTEGER,
                is_enabled BOOLEAN NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_by INTEGER,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL
            )
            """
        )
        table_names.add("agent_roles")
        planned_new_tables.add("agent_roles")

    if "agent_role_revisions" not in table_names:
        statements.append(
            """
            CREATE TABLE agent_role_revisions (
                id INTEGER NOT NULL PRIMARY KEY,
                role_id INTEGER NOT NULL,
                revision INTEGER NOT NULL,
                style_config JSON NOT NULL,
                renderer_version VARCHAR(32) NOT NULL,
                rendered_prompt TEXT NOT NULL,
                content_hash VARCHAR(64) NOT NULL,
                created_by INTEGER,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT uq_agent_role_revisions_role_revision UNIQUE (role_id, revision),
                FOREIGN KEY(role_id) REFERENCES agent_roles (id) ON DELETE CASCADE,
                FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL
            )
            """
        )
        table_names.add("agent_role_revisions")
        planned_new_tables.add("agent_role_revisions")

    if "student_incentive_events" not in table_names:
        statements.append(
            """
            CREATE TABLE student_incentive_events (
                id INTEGER NOT NULL PRIMARY KEY,
                student_id INTEGER NOT NULL,
                subject VARCHAR(32),
                conversation_id INTEGER,
                event_type VARCHAR(32) NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                payload JSON NOT NULL DEFAULT '{}',
                dedup_key VARCHAR(128) UNIQUE,
                created_by INTEGER,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(student_id) REFERENCES users (id) ON DELETE CASCADE,
                FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE SET NULL,
                FOREIGN KEY(created_by) REFERENCES users (id) ON DELETE SET NULL
            )
            """
        )
        table_names.add("student_incentive_events")
        planned_new_tables.add("student_incentive_events")

    if "student_incentive_profiles" not in table_names:
        statements.append(
            """
            CREATE TABLE student_incentive_profiles (
                id INTEGER NOT NULL PRIMARY KEY,
                student_id INTEGER NOT NULL UNIQUE,
                total_points INTEGER NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1,
                current_streak_days INTEGER NOT NULL DEFAULT 0,
                longest_streak_days INTEGER NOT NULL DEFAULT 0,
                last_valid_learning_date DATE,
                daily_points INTEGER NOT NULL DEFAULT 0,
                daily_points_date DATE,
                badges JSON NOT NULL DEFAULT '[]',
                counters JSON NOT NULL DEFAULT '{}',
                last_praise_read_at DATETIME,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(student_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )
        table_names.add("student_incentive_profiles")
        planned_new_tables.add("student_incentive_profiles")

    if "release_notes" in table_names and "release_note_read_states" not in table_names:
        statements.append(
            """
            CREATE TABLE release_note_read_states (
                id INTEGER NOT NULL PRIMARY KEY,
                student_id INTEGER NOT NULL,
                release_note_id INTEGER NOT NULL,
                read_at DATETIME NOT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT uq_release_note_read_states_student_note UNIQUE (student_id, release_note_id),
                FOREIGN KEY(release_note_id) REFERENCES release_notes (id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )
        table_names.add("release_note_read_states")
        planned_new_tables.add("release_note_read_states")

    feedback_indexes = {
        "student_feedback_read_states": [
            ("ix_student_feedback_read_states_student_id", "student_id"),
            ("ix_student_feedback_read_states_feedback_id", "feedback_id"),
            ("ix_student_feedback_read_states_read_at", "read_at"),
        ],
        "student_feedback_attachments": [
            ("ix_student_feedback_attachments_feedback_id", "feedback_id"),
            ("ix_student_feedback_attachments_student_id", "student_id"),
            ("ix_student_feedback_attachments_sha256", "sha256"),
        ],
        "release_notes": [
            ("ix_release_notes_is_published", "is_published"),
            ("ix_release_notes_published_at", "published_at"),
        ],
        "release_note_read_states": [
            ("ix_release_note_read_states_student_id", "student_id"),
            ("ix_release_note_read_states_release_note_id", "release_note_id"),
            ("ix_release_note_read_states_read_at", "read_at"),
        ],
        "agent_roles": [
            ("ix_agent_roles_name", "name"),
            ("ix_agent_roles_current_revision_id", "current_revision_id"),
            ("ix_agent_roles_is_enabled", "is_enabled"),
            ("ix_agent_roles_sort_order", "sort_order"),
        ],
        "agent_role_revisions": [
            ("ix_agent_role_revisions_role_id", "role_id"),
            ("ix_agent_role_revisions_content_hash", "content_hash"),
        ],
        "student_incentive_events": [
            ("ix_student_incentive_events_student_id", "student_id"),
            ("ix_student_incentive_events_subject", "subject"),
            ("ix_student_incentive_events_conversation_id", "conversation_id"),
            ("ix_student_incentive_events_event_type", "event_type"),
            ("ix_student_incentive_events_student_created", "student_id, created_at"),
            ("ix_student_incentive_events_student_type", "student_id, event_type"),
        ],
        "student_incentive_profiles": [
            ("ix_student_incentive_profiles_student_id", "student_id"),
        ],
    }
    for table_name, indexes in feedback_indexes.items():
        for index_name, column_name in indexes:
            if index_missing(table_name, index_name):
                statements.append(f"CREATE INDEX {index_name} ON {table_name} ({column_name})")
    if "knowledge_documents" in table_names:
        columns = {column["name"] for column in inspector.get_columns("knowledge_documents")}
        if "resource_type" not in columns:
            statements.append("ALTER TABLE knowledge_documents ADD COLUMN resource_type VARCHAR(32)")
        if "grade" not in columns:
            statements.append("ALTER TABLE knowledge_documents ADD COLUMN grade INTEGER")
        if "chapter" not in columns:
            statements.append("ALTER TABLE knowledge_documents ADD COLUMN chapter VARCHAR(255)")
        if "section" not in columns:
            statements.append("ALTER TABLE knowledge_documents ADD COLUMN section VARCHAR(255)")
        if "difficulty" not in columns:
            statements.append("ALTER TABLE knowledge_documents ADD COLUMN difficulty VARCHAR(32)")
        if "tags_json" not in columns:
            statements.append("ALTER TABLE knowledge_documents ADD COLUMN tags_json JSON")

    if "users" in table_names:
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        if "last_grade_promotion_year" not in user_columns:
            statements.append("ALTER TABLE users ADD COLUMN last_grade_promotion_year INTEGER")
        if "graduated_at" not in user_columns:
            statements.append("ALTER TABLE users ADD COLUMN graduated_at DATETIME")
        if "chat_banned_until" not in user_columns:
            statements.append("ALTER TABLE users ADD COLUMN chat_banned_until DATETIME")
        if "chat_ban_reason" not in user_columns:
            statements.append("ALTER TABLE users ADD COLUMN chat_ban_reason VARCHAR(500)")
        if "user_notice_accepted_version" not in user_columns:
            statements.append("ALTER TABLE users ADD COLUMN user_notice_accepted_version VARCHAR(32)")
        if "user_notice_accepted_at" not in user_columns:
            statements.append("ALTER TABLE users ADD COLUMN user_notice_accepted_at DATETIME")

    if "conversations" in table_names:
        conversation_columns = {column["name"] for column in inspector.get_columns("conversations")}
        if "deleted_by_student_at" not in conversation_columns:
            statements.append("ALTER TABLE conversations ADD COLUMN deleted_by_student_at DATETIME")
        if "active_practice" not in conversation_columns:
            statements.append("ALTER TABLE conversations ADD COLUMN active_practice JSON")
        if "is_archived" not in conversation_columns:
            statements.append("ALTER TABLE conversations ADD COLUMN is_archived BOOLEAN DEFAULT 0 NOT NULL")
        if "is_pinned" not in conversation_columns:
            statements.append("ALTER TABLE conversations ADD COLUMN is_pinned BOOLEAN DEFAULT 0 NOT NULL")
        if "last_message_at" not in conversation_columns:
            statements.append("ALTER TABLE conversations ADD COLUMN last_message_at DATETIME")
            if "messages" in table_names and "created_at" in conversation_columns:
                statements.append("UPDATE conversations SET last_message_at = COALESCE((SELECT MAX(created_at) FROM messages WHERE messages.conversation_id = conversations.id), created_at)")

    if "messages" in table_names:
        message_columns = {column["name"] for column in inspector.get_columns("messages")}
        if "llm_model_key" not in message_columns:
            statements.append("ALTER TABLE messages ADD COLUMN llm_model_key VARCHAR(64)")
        if "suggested_replies" not in message_columns:
            statements.append("ALTER TABLE messages ADD COLUMN suggested_replies JSON")
        if "delivery_status" not in message_columns:
            statements.append("ALTER TABLE messages ADD COLUMN delivery_status VARCHAR(16) DEFAULT 'completed' NOT NULL")
        if "failure_reason" not in message_columns:
            statements.append("ALTER TABLE messages ADD COLUMN failure_reason VARCHAR(500)")
        if "agent_role_revision_id" not in message_columns:
            statements.append("ALTER TABLE messages ADD COLUMN agent_role_revision_id INTEGER")
        if "agent_role_snapshot" not in message_columns:
            statements.append("ALTER TABLE messages ADD COLUMN agent_role_snapshot JSON")
        if "agent_role_revision_id" not in message_columns or index_missing("messages", "ix_messages_agent_role_revision_id"):
            statements.append("CREATE INDEX ix_messages_agent_role_revision_id ON messages (agent_role_revision_id)")

    if "llm_model_configs" in table_names:
        model_columns = {column["name"] for column in inspector.get_columns("llm_model_configs")}
        if "archived_at" not in model_columns:
            statements.append("ALTER TABLE llm_model_configs ADD COLUMN archived_at DATETIME")
        if "vision_understanding_priority" not in model_columns:
            statements.append("ALTER TABLE llm_model_configs ADD COLUMN vision_understanding_priority BOOLEAN DEFAULT 0 NOT NULL")

    if "notifications" in table_names:
        notification_columns = {column["name"] for column in inspector.get_columns("notifications")}
        if "archived_at" not in notification_columns:
            statements.append("ALTER TABLE notifications ADD COLUMN archived_at DATETIME")

    if "student_feedback" in table_names:
        feedback_columns = {column["name"] for column in inspector.get_columns("student_feedback")}
        if "archived_at" not in feedback_columns:
            statements.append("ALTER TABLE student_feedback ADD COLUMN archived_at DATETIME")
        if "archived_at" not in feedback_columns or index_missing("student_feedback", "ix_student_feedback_archived_at"):
            statements.append("CREATE INDEX ix_student_feedback_archived_at ON student_feedback (archived_at)")

    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
        if "knowledge_documents" in table_names:
            connection.execute(
                text(
                    "UPDATE knowledge_documents "
                    "SET resource_type = 'knowledge_note' "
                    "WHERE resource_type IS NULL OR resource_type = ''"
                )
            )
            connection.execute(
                text(
                    "UPDATE knowledge_documents "
                    "SET tags_json = '[]' "
                    "WHERE tags_json IS NULL OR tags_json = ''"
                )
            )
        if "messages" in table_names:
            connection.execute(
                text(
                    "UPDATE messages "
                    "SET suggested_replies = '[]' "
                    "WHERE suggested_replies IS NULL OR suggested_replies = ''"
                )
            )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
