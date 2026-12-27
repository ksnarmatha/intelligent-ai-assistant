import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("GEMINI_API_KEY", "test-api-key")
os.environ.setdefault("DB_USER", "test-user")
os.environ.setdefault("DB_PASSWORD", "test-password")
os.environ.setdefault("DB_HOST", "localhost")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test-database")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-with-more-than-thirty-two-bytes")
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "30")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main
from app.database import Base, get_db
from app.models import Conversation


class AuthenticationDatabaseIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine)

        def override_get_db():
            with self.session_factory() as session:
                yield session

        main.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(main.app, raise_server_exceptions=False)

    def tearDown(self):
        main.app.dependency_overrides.clear()
        self.engine.dispose()

    def register_and_login(self, email):
        registration = self.client.post(
            "/auth/register",
            json={"email": email, "password": "a-secure-password"},
        )
        self.assertEqual(registration.status_code, 201)
        login = self.client.post(
            "/auth/login",
            json={"email": email, "password": "a-secure-password"},
        )
        self.assertEqual(login.status_code, 200)
        return registration.json()["id"], {
            "Authorization": f"Bearer {login.json()['access_token']}"
        }

    def test_registration_login_and_conversations_are_isolated_by_owner(self):
        alice_id, alice_headers = self.register_and_login("alice@example.com")
        bob_id, bob_headers = self.register_and_login("bob@example.com")

        with patch.object(
            main.client.models,
            "generate_content",
            return_value=SimpleNamespace(text="Alice's answer"),
        ):
            alice_ask = self.client.post(
                "/ask",
                json={"question": "Alice's question"},
                headers=alice_headers,
            )
        self.assertEqual(alice_ask.status_code, 200)
        alice_conversation_id = alice_ask.json()["id"]

        with self.session_factory() as session:
            bob_conversation = Conversation(
                question="Bob's question",
                answer="Bob's answer",
                user_id=bob_id,
            )
            legacy_conversation = Conversation(
                question="Legacy question",
                answer="Legacy answer",
            )
            session.add_all([bob_conversation, legacy_conversation])
            session.commit()
            bob_conversation_id = bob_conversation.id
            legacy_conversation_id = legacy_conversation.id

        alice_list = self.client.get("/conversations", headers=alice_headers)
        bob_list = self.client.get("/conversations", headers=bob_headers)
        self.assertEqual(
            [item["id"] for item in alice_list.json()],
            [alice_conversation_id],
        )
        self.assertEqual(
            [item["id"] for item in bob_list.json()],
            [bob_conversation_id],
        )
        self.assertNotEqual(alice_id, bob_id)

        for conversation_id in (bob_conversation_id, legacy_conversation_id):
            with self.subTest(conversation_id=conversation_id):
                read_response = self.client.get(
                    f"/conversations/{conversation_id}",
                    headers=alice_headers,
                )
                delete_response = self.client.delete(
                    f"/conversations/{conversation_id}",
                    headers=alice_headers,
                )
                self.assertEqual(read_response.status_code, 404)
                self.assertEqual(delete_response.status_code, 404)

        bob_read = self.client.get(
            f"/conversations/{bob_conversation_id}",
            headers=bob_headers,
        )
        self.assertEqual(bob_read.status_code, 200)
        self.assertEqual(bob_read.json()["question"], "Bob's question")


if __name__ == "__main__":
    unittest.main()
