"""Store the approved classroom for new campus student accounts."""

from alembic import op
import sqlalchemy as sa

revision = "20261204_0030"
down_revision = "20261124_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("campus_roster_students")
    if any(column["name"] == "classroom_id" for column in columns):
        return
    with op.batch_alter_table("campus_roster_students") as batch:
        batch.add_column(sa.Column("classroom_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_campus_roster_students_classroom_id", "classrooms",
            ["classroom_id"], ["id"], ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("campus_roster_students") as batch:
        batch.drop_constraint("fk_campus_roster_students_classroom_id", type_="foreignkey")
        batch.drop_column("classroom_id")
