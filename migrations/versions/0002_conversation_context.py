"""Persist conversation threads for context-aware assistant responses."""

import sqlalchemy as sa
from alembic import op

revision = "0002_conversation_context"
down_revision = "0001_auth_user_ownership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "conversation_id" not in {
        column["name"] for column in inspector.get_columns("conversations")
    }:
        op.add_column(
            "conversations",
            sa.Column("conversation_id", sa.Integer(), nullable=True),
        )

    inspector = sa.inspect(bind)
    foreign_keys = inspector.get_foreign_keys("conversations")
    has_thread_foreign_key = any(
        foreign_key.get("constrained_columns") == ["conversation_id"]
        and foreign_key.get("referred_table") == "conversations"
        and foreign_key.get("referred_columns") == ["id"]
        for foreign_key in foreign_keys
    )
    if not has_thread_foreign_key:
        with op.batch_alter_table("conversations") as batch_op:
            batch_op.create_foreign_key(
                "fk_conversations_conversation_id_conversations",
                "conversations",
                ["conversation_id"],
                ["id"],
            )

    op.execute(
        sa.text(
            "UPDATE conversations SET conversation_id = id "
            "WHERE conversation_id IS NULL"
        )
    )

    inspector = sa.inspect(bind)
    if not any(
        index.get("column_names") == ["conversation_id"]
        for index in inspector.get_indexes("conversations")
    ):
        op.create_index(
            "ix_conversations_conversation_id",
            "conversations",
            ["conversation_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "conversation_id" not in {
        column["name"] for column in inspector.get_columns("conversations")
    }:
        return

    if any(
        index.get("column_names") == ["conversation_id"]
        for index in inspector.get_indexes("conversations")
    ):
        op.drop_index("ix_conversations_conversation_id", table_name="conversations")

    if any(
        foreign_key.get("name") == "fk_conversations_conversation_id_conversations"
        for foreign_key in inspector.get_foreign_keys("conversations")
    ):
        with op.batch_alter_table("conversations") as batch_op:
            batch_op.drop_constraint(
                "fk_conversations_conversation_id_conversations",
                type_="foreignkey",
            )

    op.drop_column("conversations", "conversation_id")
