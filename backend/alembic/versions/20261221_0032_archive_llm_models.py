"""Preserve historical model associations on deletion."""

import sqlalchemy as sa
from alembic import op

revision = "20261221_0032"
down_revision = "20261216_0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("llm_model_configs")
    if not any(column["name"] == "archived_at" for column in columns):
        op.add_column("llm_model_configs", sa.Column("archived_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("llm_model_configs", "archived_at")
