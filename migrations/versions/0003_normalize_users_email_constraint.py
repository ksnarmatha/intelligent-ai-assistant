"""Normalize the users email unique constraint name."""

import sqlalchemy as sa
from alembic import op

revision = "0003_email_constraint"
down_revision = "0002_conversation_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    constraints = inspector.get_unique_constraints("users")
    names = {
        constraint["name"]
        for constraint in constraints
        if constraint.get("column_names") == ["email"]
    }

    if "uq_users_email" in names:
        return

    if "users_email_key" not in names:
        raise RuntimeError("Expected email unique constraint was not found.")

    op.execute(
        sa.text("ALTER TABLE users RENAME CONSTRAINT users_email_key TO uq_users_email")
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    constraints = inspector.get_unique_constraints("users")
    names = {
        constraint["name"]
        for constraint in constraints
        if constraint.get("column_names") == ["email"]
    }

    if "users_email_key" in names:
        return

    if "uq_users_email" not in names:
        raise RuntimeError("Expected email unique constraint was not found.")

    op.execute(
        sa.text("ALTER TABLE users RENAME CONSTRAINT uq_users_email TO users_email_key")
    )
