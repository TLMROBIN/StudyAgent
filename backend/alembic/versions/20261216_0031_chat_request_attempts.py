"""Persist chat request identities before generation."""

from alembic import op
import sqlalchemy as sa

revision = "20261216_0031"
down_revision = "20261204_0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Application bootstrap also creates missing tables from current ORM metadata.
    if sa.inspect(op.get_bind()).has_table("chat_request_attempts"):
        return
    op.create_table(
        "chat_request_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id_hash", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("user_message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="SET NULL")),
        sa.Column("assistant_message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="SET NULL")),
        sa.Column(
            "previous_attempt_id", sa.Integer(),
            sa.ForeignKey("chat_request_attempts.id", ondelete="SET NULL"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "request_id_hash", name="uq_chat_request_attempt_owner_request"),
        sa.UniqueConstraint("previous_attempt_id", name="uq_chat_request_attempt_previous"),
    )


def downgrade() -> None:
    op.drop_table("chat_request_attempts")
