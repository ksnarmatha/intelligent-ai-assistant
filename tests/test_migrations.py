import importlib
import unittest

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration = importlib.import_module("migrations.versions.0001_auth_user_ownership")
context_migration = importlib.import_module(
    "migrations.versions.0002_conversation_context"
)


class OwnershipMigrationTests(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        self.connection = self.engine.connect()
        self.connection.execute(
            sa.text(
                "CREATE TABLE conversations ("
                "id INTEGER PRIMARY KEY, question TEXT NOT NULL, "
                "answer TEXT NOT NULL, created_at DATETIME NOT NULL)"
            )
        )
        self.connection.execute(
            sa.text(
                "INSERT INTO conversations (id, question, answer, created_at) "
                "VALUES (1, 'legacy question', 'legacy answer', "
                "'2026-01-01 00:00:00')"
            )
        )
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        self.engine.dispose()

    def run_upgrade(self):
        context = MigrationContext.configure(self.connection)
        with Operations.context(context):
            migration.upgrade()

    def run_context_upgrade(self):
        context = MigrationContext.configure(self.connection)
        with Operations.context(context):
            context_migration.upgrade()

    def run_context_downgrade(self):
        context = MigrationContext.configure(self.connection)
        with Operations.context(context):
            context_migration.downgrade()

    def test_auth_upgrade_preserves_legacy_conversations_and_is_idempotent(self):
        self.run_upgrade()
        self.run_upgrade()

        conversation = self.connection.execute(
            sa.text("SELECT * FROM conversations WHERE id=1")
        ).one()
        self.assertEqual(
            tuple(conversation)[:4],
            (1, "legacy question", "legacy answer", "2026-01-01 00:00:00"),
        )
        self.assertIn(
            "users",
            sa.inspect(self.connection).get_table_names(),
        )
        foreign_keys = sa.inspect(self.connection).get_foreign_keys("conversations")
        self.assertTrue(
            any(
                key["constrained_columns"] == ["user_id"]
                and key["referred_table"] == "users"
                for key in foreign_keys
            )
        )

    def test_context_migration_backfills_and_downgrade_preserves_messages(self):
        self.run_upgrade()
        self.run_context_upgrade()
        self.run_context_upgrade()

        conversation = self.connection.execute(
            sa.text(
                "SELECT id, question, answer, user_id, conversation_id "
                "FROM conversations WHERE id=1"
            )
        ).one()
        self.assertEqual(
            tuple(conversation),
            (1, "legacy question", "legacy answer", None, 1),
        )
        self.run_context_downgrade()

        remaining = self.connection.execute(
            sa.text("SELECT id, question, answer FROM conversations WHERE id=1")
        ).one()
        self.assertEqual(tuple(remaining), (1, "legacy question", "legacy answer"))
        self.assertNotIn(
            "conversation_id",
            {
                column["name"]
                for column in sa.inspect(self.connection).get_columns("conversations")
            },
        )


if __name__ == "__main__":
    unittest.main()
