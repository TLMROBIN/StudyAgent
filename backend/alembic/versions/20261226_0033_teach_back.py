"""Isolate optional teach-back state and history from ordinary messages."""

from alembic import op
import sqlalchemy as sa


revision = "20261226_0033"
down_revision = "20261227_0035_qp"
branch_labels = None
depends_on = None

STATE = "chat_teach_back_state"
TURN = "chat_teach_back_turn"


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if STATE not in tables:
        op.create_table(
            STATE,
            sa.Column("conversation_id", sa.Integer, sa.ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("version", sa.Integer, nullable=False),
            sa.Column("mode", sa.String(16), nullable=False),
            sa.Column("episode_id", sa.String(32)),
            sa.Column("anchor_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="SET NULL")),
            sa.Column("task_start_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="SET NULL")),
            sa.Column("target", sa.String(12)),
            sa.Column("context_digest", sa.String(64)),
            sa.Column("pending_attempt_id", sa.Integer, sa.ForeignKey("chat_request_attempts.id", ondelete="SET NULL")),
            sa.Column("probe_count", sa.Integer, nullable=False),
            *_timestamps(),
        )
    if TURN not in tables:
        op.create_table(
            TURN,
            sa.Column("attempt_id", sa.Integer, sa.ForeignKey("chat_request_attempts.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("conversation_id", sa.Integer, sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
            sa.Column("episode_id", sa.String(32), nullable=False),
            sa.Column("anchor_message_id", sa.Integer, sa.ForeignKey("messages.id", ondelete="SET NULL")),
            sa.Column("target", sa.String(12), nullable=False),
            sa.Column("context_digest", sa.String(64), nullable=False),
            sa.Column("request_id", sa.String(64), nullable=False),
            sa.Column("student_text", sa.Text),
            sa.Column("input_version", sa.Integer, nullable=False),
            sa.Column("phase", sa.String(16), nullable=False),
            sa.Column("payload_model", sa.JSON, nullable=False),
            sa.Column("reservation_json", sa.JSON),
            sa.Column("settlement_json", sa.JSON),
            sa.Column("public_reply", sa.Text),
            sa.Column("result_action", sa.String(24)),
            sa.Column("result_gap", sa.String(24)),
            sa.Column("result_version", sa.Integer),
            sa.Column("result_mode", sa.String(16)),
            sa.Column("error_code", sa.String(48)),
            *_timestamps(),
        )
        op.create_index("ix_chat_teach_back_turn_history", TURN, ["conversation_id", "episode_id", "attempt_id"])


def downgrade() -> None:
    op.drop_table(TURN)
    op.drop_table(STATE)
