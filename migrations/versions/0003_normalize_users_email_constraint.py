"""Normalize the users email unique constraint name."""

import re

import sqlalchemy as sa
from alembic import op

revision = "0003_email_constraint"
down_revision = "0002_conversation_context"
branch_labels = None
depends_on = None

_TABLE_NAME = "users"
_EMAIL_COLUMN = "email"
_CANONICAL_CONSTRAINT = "uq_users_email"
_LEGACY_CONSTRAINT = "users_email_key"

_INDEX_STATE_QUERY = sa.text(
    """
    SELECT
        index_data.indisvalid AS is_valid,
        index_data.indisready AS is_ready,
        index_data.indislive AS is_live,
        index_data.indisunique AS is_unique,
        index_data.indpred IS NULL AS is_not_partial,
        index_data.indexprs IS NULL AS has_no_expressions,
        index_data.indnkeyatts = 1 AS has_one_key_column,
        index_data.indnatts = index_data.indnkeyatts AS has_no_included_columns,
        index_data.indoption[0] = 0 AS has_default_sort_order,
        access_method.amname AS access_method,
        ARRAY(
            SELECT attribute.attname
            FROM unnest(index_data.indkey) WITH ORDINALITY
                AS key_column(attnum, ordinal)
            JOIN pg_attribute AS attribute
                ON attribute.attrelid = index_data.indrelid
                AND attribute.attnum = key_column.attnum
            WHERE key_column.ordinal <= index_data.indnkeyatts
            ORDER BY key_column.ordinal
        ) AS key_columns,
        NOT EXISTS (
            SELECT 1
            FROM pg_constraint AS attached_constraint
            WHERE attached_constraint.conindid = index_data.indexrelid
        ) AS is_standalone
    FROM pg_index AS index_data
    JOIN pg_class AS index_relation
        ON index_relation.oid = index_data.indexrelid
    JOIN pg_class AS table_relation
        ON table_relation.oid = index_data.indrelid
    JOIN pg_namespace AS table_schema
        ON table_schema.oid = table_relation.relnamespace
    JOIN pg_am AS access_method
        ON access_method.oid = index_relation.relam
    WHERE table_schema.nspname = :schema_name
        AND table_relation.relname = :table_name
        AND index_relation.relname = :index_name
    """
)

_UNIQUE_CONSTRAINTS_QUERY = sa.text(
    """
    SELECT
        constraint_data.conname AS name,
        ARRAY(
            SELECT attribute.attname
            FROM unnest(constraint_data.conkey) WITH ORDINALITY
                AS key_column(attnum, ordinal)
            JOIN pg_attribute AS attribute
                ON attribute.attrelid = constraint_data.conrelid
                AND attribute.attnum = key_column.attnum
            ORDER BY key_column.ordinal
        ) AS column_names
    FROM pg_constraint AS constraint_data
    JOIN pg_class AS table_relation
        ON table_relation.oid = constraint_data.conrelid
    JOIN pg_namespace AS table_schema
        ON table_schema.oid = table_relation.relnamespace
    WHERE constraint_data.contype = 'u'
        AND table_schema.nspname = :schema_name
        AND table_relation.relname = :table_name
    """
)


def _require_postgresql(bind: sa.engine.Connection) -> None:
    if bind.dialect.name != "postgresql":
        raise RuntimeError("Migration 0003 requires PostgreSQL.")


def _users_schema(bind: sa.engine.Connection) -> str:
    inspector = sa.inspect(bind)
    if not inspector.has_table(_TABLE_NAME):
        raise RuntimeError("The users table was not found.")

    table = bind.execute(
        sa.text(
            """
            SELECT table_schema.nspname, table_relation.relkind
            FROM pg_class AS table_relation
            JOIN pg_namespace AS table_schema
                ON table_schema.oid = table_relation.relnamespace
            WHERE table_relation.oid = to_regclass(:table_name)
            """
        ),
        {"table_name": _TABLE_NAME},
    ).one_or_none()
    if table is None:
        raise RuntimeError("Could not resolve the users table in the search path.")
    schema, relation_kind = table
    if relation_kind != "r":
        raise RuntimeError(
            "The users table is not a regular PostgreSQL table; this migration "
            "does not support partitioned or foreign tables."
        )
    return schema


def _quoted(bind: sa.engine.Connection, identifier: str) -> str:
    return bind.dialect.identifier_preparer.quote(identifier)


def _quoted_users_table(bind: sa.engine.Connection, schema: str) -> str:
    preparer = bind.dialect.identifier_preparer
    return f"{preparer.quote_schema(schema)}.{preparer.quote(_TABLE_NAME)}"


def _unique_constraints(
    bind: sa.engine.Connection, schema: str
) -> list[dict[str, object]]:
    return [
        dict(constraint)
        for constraint in bind.execute(
            _UNIQUE_CONSTRAINTS_QUERY,
            {"schema_name": schema, "table_name": _TABLE_NAME},
        ).mappings()
    ]


def _unique_indexes(inspector: sa.Inspector, schema: str) -> list[dict[str, object]]:
    return [
        index
        for index in inspector.get_indexes(_TABLE_NAME, schema=schema)
        if index.get("unique") and not index.get("duplicates_constraint")
    ]


def _index_references_email(index: dict[str, object]) -> bool:
    columns = index.get("column_names") or []
    if _EMAIL_COLUMN in columns:
        return True

    expressions = index.get("expressions") or []
    return any(
        re.search(r"\bemail\b", str(expression), re.IGNORECASE)
        for expression in expressions
    )


def _constraint_names(
    inspector: sa.Inspector, schema: str, unique_constraints: list[dict[str, object]]
) -> set[str]:
    names = {
        str(constraint["name"])
        for constraint in unique_constraints
        if constraint.get("name")
    }
    primary_key_name = inspector.get_pk_constraint(_TABLE_NAME, schema=schema).get(
        "name"
    )
    if primary_key_name:
        names.add(str(primary_key_name))
    for constraint in inspector.get_check_constraints(_TABLE_NAME, schema=schema):
        if constraint.get("name"):
            names.add(str(constraint["name"]))
    for constraint in inspector.get_foreign_keys(_TABLE_NAME, schema=schema):
        if constraint.get("name"):
            names.add(str(constraint["name"]))
    return names


def _ensure_target_name_available(
    inspector: sa.Inspector,
    schema: str,
    unique_constraints: list[dict[str, object]],
    *,
    target_name: str,
    allowed_index_name: str | None = None,
) -> None:
    if target_name in _constraint_names(inspector, schema, unique_constraints):
        raise RuntimeError(
            f"Cannot normalize email uniqueness: constraint name "
            f"{target_name!r} is already in use."
        )

    conflicting_indexes = [
        index
        for index in inspector.get_indexes(_TABLE_NAME, schema=schema)
        if index.get("name") == target_name and index.get("name") != allowed_index_name
    ]
    if conflicting_indexes:
        raise RuntimeError(
            f"Cannot normalize email uniqueness: index name "
            f"{target_name!r} is already in use."
        )


def _validated_standalone_email_index(
    bind: sa.engine.Connection, schema: str, index: dict[str, object]
) -> str:
    index_name = index.get("name")
    columns = index.get("column_names")
    options = index.get("dialect_options") or {}
    expressions = index.get("expressions") or []

    if (
        not isinstance(index_name, str)
        or columns != [_EMAIL_COLUMN]
        or expressions
        or options.get("postgresql_where") is not None
    ):
        raise RuntimeError(
            "The users email unique index is partial, expression-based, or "
            "otherwise unsupported."
        )

    index_state = (
        bind.execute(
            _INDEX_STATE_QUERY,
            {
                "schema_name": schema,
                "table_name": _TABLE_NAME,
                "index_name": index_name,
            },
        )
        .mappings()
        .one_or_none()
    )
    if (
        index_state is None
        or not index_state["is_valid"]
        or not index_state["is_ready"]
        or not index_state["is_live"]
        or not index_state["is_unique"]
        or not index_state["is_not_partial"]
        or not index_state["has_no_expressions"]
        or not index_state["has_one_key_column"]
        or not index_state["has_no_included_columns"]
        or not index_state["has_default_sort_order"]
        or index_state["access_method"] != "btree"
        or list(index_state["key_columns"] or []) != [_EMAIL_COLUMN]
        or not index_state["is_standalone"]
    ):
        raise RuntimeError(
            "The users email unique index is not a valid standalone unique "
            "btree index on exactly email using the default sort order."
        )
    return index_name


def _rename_constraint(
    bind: sa.engine.Connection,
    table_sql: str,
    old_name: str,
    new_name: str,
) -> None:
    op.execute(
        sa.text(
            f"ALTER TABLE {table_sql} RENAME CONSTRAINT "
            f"{_quoted(bind, old_name)} TO {_quoted(bind, new_name)}"
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    _require_postgresql(bind)
    schema = _users_schema(bind)
    inspector = sa.inspect(bind)
    constraints = _unique_constraints(bind, schema)
    indexes = _unique_indexes(inspector, schema)
    email_constraints = [
        constraint
        for constraint in constraints
        if constraint.get("column_names") == [_EMAIL_COLUMN]
    ]
    related_indexes = [index for index in indexes if _index_references_email(index)]

    named_canonical = [
        constraint
        for constraint in constraints
        if constraint.get("name") == _CANONICAL_CONSTRAINT
    ]
    if named_canonical:
        if named_canonical[0].get("column_names") != [_EMAIL_COLUMN]:
            raise RuntimeError(
                "The canonical users email constraint name is used for a "
                "different unique constraint."
            )
        if len(email_constraints) != 1:
            raise RuntimeError(
                "The canonical users email constraint is accompanied by another "
                "unique constraint; the schema is ambiguous."
            )
        if email_constraints[0].get("name") != _CANONICAL_CONSTRAINT:
            raise RuntimeError(
                "The canonical users email constraint is not the sole unique "
                "constraint on users.email."
            )
        if related_indexes:
            raise RuntimeError(
                "The canonical users email constraint and a standalone unique "
                "email index both exist; the schema is ambiguous."
            )
        return

    named_legacy = [
        constraint
        for constraint in constraints
        if constraint.get("name") == _LEGACY_CONSTRAINT
    ]
    if named_legacy and named_legacy[0].get("column_names") != [_EMAIL_COLUMN]:
        raise RuntimeError(
            "The legacy users email constraint name is used for a different "
            "unique constraint."
        )

    if len(email_constraints) > 1:
        raise RuntimeError(
            "Multiple unique constraints cover users.email; the schema is ambiguous."
        )

    if email_constraints:
        if related_indexes:
            raise RuntimeError(
                "Both a unique constraint and a standalone unique email index "
                "exist; the schema is ambiguous."
            )
        constraint_name = email_constraints[0].get("name")
        if not isinstance(constraint_name, str):
            raise RuntimeError("The email unique constraint has no usable name.")
        _ensure_target_name_available(
            inspector,
            schema,
            constraints,
            target_name=_CANONICAL_CONSTRAINT,
        )
        _rename_constraint(
            bind,
            _quoted_users_table(bind, schema),
            constraint_name,
            _CANONICAL_CONSTRAINT,
        )
        return

    if len(related_indexes) > 1:
        raise RuntimeError(
            "Multiple unique indexes reference users.email; the schema is ambiguous."
        )
    if related_indexes:
        index = related_indexes[0]
        index_name = _validated_standalone_email_index(bind, schema, index)
        _ensure_target_name_available(
            inspector,
            schema,
            constraints,
            target_name=_CANONICAL_CONSTRAINT,
            allowed_index_name=index_name,
        )
        op.execute(
            sa.text(
                f"ALTER TABLE {_quoted_users_table(bind, schema)} "
                f"ADD CONSTRAINT {_quoted(bind, _CANONICAL_CONSTRAINT)} "
                f"UNIQUE USING INDEX {_quoted(bind, index_name)}"
            )
        )
        return

    raise RuntimeError(
        "No validated unique constraint or standalone unique index exists "
        "on users.email; migration cannot safely normalize email uniqueness."
    )


def downgrade() -> None:
    bind = op.get_bind()
    _require_postgresql(bind)
    schema = _users_schema(bind)
    inspector = sa.inspect(bind)
    constraints = _unique_constraints(bind, schema)
    indexes = _unique_indexes(inspector, schema)
    email_constraints = [
        constraint
        for constraint in constraints
        if constraint.get("column_names") == [_EMAIL_COLUMN]
    ]

    named_canonical = [
        constraint
        for constraint in constraints
        if constraint.get("name") == _CANONICAL_CONSTRAINT
    ]
    if named_canonical and named_canonical[0].get("column_names") != [_EMAIL_COLUMN]:
        raise RuntimeError(
            "The canonical users email constraint name is used for a "
            "different unique constraint."
        )

    named_legacy = [
        constraint
        for constraint in constraints
        if constraint.get("name") == _LEGACY_CONSTRAINT
    ]
    if named_legacy and named_legacy[0].get("column_names") != [_EMAIL_COLUMN]:
        raise RuntimeError(
            "The legacy users email constraint name is used for a different "
            "unique constraint."
        )

    if named_canonical and named_legacy:
        raise RuntimeError(
            "Both canonical and legacy users email constraints exist; the "
            "schema is ambiguous."
        )
    if named_legacy:
        if len(email_constraints) != 1:
            raise RuntimeError(
                "The legacy users email constraint is accompanied by another "
                "unique constraint; the schema is ambiguous."
            )
        return
    if not named_canonical:
        raise RuntimeError(
            "The canonical users email unique constraint was not found; "
            "downgrade cannot safely rename it."
        )
    if len(email_constraints) != 1:
        raise RuntimeError(
            "The canonical users email constraint is accompanied by another "
            "unique constraint; the schema is ambiguous."
        )
    if any(_index_references_email(index) for index in indexes):
        raise RuntimeError(
            "A standalone unique email index also exists; downgrade is ambiguous."
        )

    _ensure_target_name_available(
        inspector,
        schema,
        constraints,
        target_name=_LEGACY_CONSTRAINT,
    )
    _rename_constraint(
        bind,
        _quoted_users_table(bind, schema),
        _CANONICAL_CONSTRAINT,
        _LEGACY_CONSTRAINT,
    )
