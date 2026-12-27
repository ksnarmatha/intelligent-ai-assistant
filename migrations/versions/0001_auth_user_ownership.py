"""Add users and conversation ownership without dropping existing data."""

import sqlalchemy as sa
from alembic import op

revision = "0001_auth_user_ownership"
down_revision = None
branch_labels = None
depends_on = None


def _has_unique_email(bind: sa.engine.Connection) -> bool:
    inspector = sa.inspect(bind)
    if any(
        constraint.get("column_names") == ["email"]
        for constraint in inspector.get_unique_constraints("users")
    ):
        return True
    return any(
        index.get("unique") and index.get("column_names") == ["email"]
        for index in inspector.get_indexes("users")
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("email", sa.String(length=255), nullable=False),
            sa.Column("hashed_password", sa.String(length=255), nullable=False),
            sa.Column(
                "is_active",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint("email", name="uq_users_email"),
        )
    else:
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        required_user_columns = {"id", "email", "hashed_password"}
        missing_user_columns = required_user_columns - user_columns
        if missing_user_columns:
            missing = ", ".join(sorted(missing_user_columns))
            raise RuntimeError(
                f"Existing users table is missing required columns: {missing}"
            )
        if "is_active" not in user_columns:
            op.add_column(
                "users",
                sa.Column(
                    "is_active",
                    sa.Boolean(),
                    server_default=sa.true(),
                    nullable=False,
                ),
            )
        if "created_at" not in user_columns:
            op.add_column(
                "users",
                sa.Column(
                    "created_at",
                    sa.DateTime(timezone=True),
                    server_default=sa.func.now(),
                    nullable=False,
                ),
            )

        if not _has_unique_email(bind):
            duplicate = bind.execute(
                sa.text(
                    "SELECT email FROM users GROUP BY email HAVING count(*) > 1 LIMIT 1"
                )
            ).first()
            if duplicate is not None:
                raise RuntimeError(
                    "Cannot add unique user emails while duplicates exist."
                )
            op.create_unique_constraint("uq_users_email", "users", ["email"])

    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "conversations" not in tables:
        op.create_table(
            "conversations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("question", sa.Text(), nullable=False),
            sa.Column("answer", sa.Text(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        )
    else:
        conversation_columns = {
            column["name"] for column in inspector.get_columns("conversations")
        }
        required_conversation_columns = {
            "id",
            "question",
            "answer",
            "created_at",
        }
        missing_conversation_columns = (
            required_conversation_columns - conversation_columns
        )
        if missing_conversation_columns:
            missing = ", ".join(sorted(missing_conversation_columns))
            raise RuntimeError(
                f"Existing conversations table is missing required columns: {missing}"
            )
        foreign_keys = inspector.get_foreign_keys("conversations")
        has_user_foreign_key = any(
            foreign_key.get("constrained_columns") == ["user_id"]
            and foreign_key.get("referred_table") == "users"
            and foreign_key.get("referred_columns") == ["id"]
            for foreign_key in foreign_keys
        )
        has_user_id = "user_id" in conversation_columns

        if not has_user_id or not has_user_foreign_key:
            with op.batch_alter_table("conversations") as batch_op:
                if not has_user_id:
                    batch_op.add_column(sa.Column("user_id", sa.Integer()))
                if not has_user_foreign_key:
                    batch_op.create_foreign_key(
                        "fk_conversations_user_id_users",
                        "users",
                        ["user_id"],
                        ["id"],
                    )

    inspector = sa.inspect(bind)
    if not any(
        index.get("column_names") == ["user_id"]
        for index in inspector.get_indexes("conversations")
    ):
        op.create_index(
            "ix_conversations_user_id",
            "conversations",
            ["user_id"],
        )


def downgrade() -> None:
    raise RuntimeError(
        "This migration is intentionally non-destructive; restore from a "
        "verified backup if a rollback is required."
    )
