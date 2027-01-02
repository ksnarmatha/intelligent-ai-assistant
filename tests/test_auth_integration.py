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
from app.rate_limit import get_rate_limit_service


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
        main.app.dependency_overrides[get_rate_limit_service] = lambda: SimpleNamespace(
            check_registration=lambda request: None,
            check_login=lambda request, email: None,
            record_login_failure=lambda http_request, email: None,
            reset_login_failures=lambda email: None,
            check_ask=lambda user_id: None,
            check_conversation=lambda user_id: None,
        )
        self.token_count_patcher = patch.object(
            main.client.models,
            "count_tokens",
            return_value=SimpleNamespace(total_tokens=100),
        )
        self.token_count_patcher.start()
        self.client = TestClient(main.app, raise_server_exceptions=False)

    def tearDown(self):
        main.app.dependency_overrides.clear()
        self.token_count_patcher.stop()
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

    def create_conversation_thread(self, user_id):
        with self.session_factory() as session:
            root = Conversation(
                question="Root question",
                answer="Root answer",
                user_id=user_id,
            )
            session.add(root)
            session.flush()
            root.conversation_id = root.id
            child = Conversation(
                question="Follow-up question",
                answer="Follow-up answer",
                user_id=user_id,
                conversation_id=root.id,
            )
            session.add(child)
            session.flush()
            root_id = root.id
            child_id = child.id
            session.commit()
        return root_id, child_id

    def test_unauthenticated_user_cannot_access_conversation_messages(self):
        user_id, _ = self.register_and_login("messages-owner@example.com")
        root_id, _ = self.create_conversation_thread(user_id)

        response = self.client.get(f"/conversations/{root_id}/messages")

        self.assertEqual(response.status_code, 401)

    def test_user_cannot_access_another_users_conversation_messages(self):
        owner_id, _ = self.register_and_login("messages-owner@example.com")
        _, other_user_headers = self.register_and_login("messages-other@example.com")
        root_id, _ = self.create_conversation_thread(owner_id)

        response = self.client.get(
            f"/conversations/{root_id}/messages",
            headers=other_user_headers,
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")

    def test_owner_can_access_conversation_messages(self):
        user_id, headers = self.register_and_login("messages-owner@example.com")
        root_id, _ = self.create_conversation_thread(user_id)

        response = self.client.get(
            f"/conversations/{root_id}/messages",
            headers=headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(message["question"], message["answer"]) for message in response.json()],
            [
                ("Root question", "Root answer"),
                ("Follow-up question", "Follow-up answer"),
            ],
        )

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
            session.add(bob_conversation)
            session.flush()
            bob_conversation.conversation_id = bob_conversation.id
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
        alice_history = self.client.get(
            f"/conversations/{alice_conversation_id}/messages",
            headers=alice_headers,
        )
        self.assertEqual(
            [item["question"] for item in alice_history.json()],
            ["Alice's question"],
        )
        self.assertNotEqual(alice_id, bob_id)

        for conversation_id in (bob_conversation_id, legacy_conversation_id):
            with self.subTest(conversation_id=conversation_id):
                with patch.object(main.client.models, "generate_content") as generate:
                    ask_response = self.client.post(
                        "/ask",
                        json={
                            "question": "Can I continue this?",
                            "conversation_id": conversation_id,
                        },
                        headers=alice_headers,
                    )
                read_response = self.client.get(
                    f"/conversations/{conversation_id}",
                    headers=alice_headers,
                )
                delete_response = self.client.delete(
                    f"/conversations/{conversation_id}",
                    headers=alice_headers,
                )
                self.assertEqual(ask_response.status_code, 404)
                self.assertEqual(read_response.status_code, 404)
                self.assertEqual(delete_response.status_code, 404)
                generate.assert_not_called()

        bob_read = self.client.get(
            f"/conversations/{bob_conversation_id}",
            headers=bob_headers,
        )
        self.assertEqual(bob_read.status_code, 200)
        self.assertEqual(bob_read.json()["question"], "Bob's question")

    def test_delete_child_message_returns_not_found_without_deleting_thread(self):
        user_id, headers = self.register_and_login("child-delete@example.com")
        with self.session_factory() as session:
            root = Conversation(
                question="Root question",
                answer="Root answer",
                user_id=user_id,
            )
            session.add(root)
            session.flush()
            root.conversation_id = root.id
            child = Conversation(
                question="Child question",
                answer="Child answer",
                user_id=user_id,
                conversation_id=root.id,
            )
            session.add(child)
            session.flush()
            root_id = root.id
            child_id = child.id
            session.commit()

        response = self.client.delete(
            f"/conversations/{child_id}",
            headers=headers,
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")

        with self.session_factory() as session:
            self.assertIsNotNone(session.get(Conversation, root_id))
            self.assertIsNotNone(session.get(Conversation, child_id))

    def test_follow_up_context_persists_across_client_restart_and_is_thread_scoped(
        self,
    ):
        _, headers = self.register_and_login("memory@example.com")
        generated_responses = [
            SimpleNamespace(text="Machine learning answer"),
            SimpleNamespace(text="Types answer"),
            SimpleNamespace(text="Cooking answer"),
            SimpleNamespace(text="Follow-up answer"),
        ]

        with patch.object(
            main.client.models,
            "generate_content",
            side_effect=generated_responses,
        ) as generate:
            first_turn = self.client.post(
                "/ask",
                json={"question": "What is machine learning?"},
                headers=headers,
            )
            conversation_id = first_turn.json()["conversation_id"]
            self.client.close()

            restarted_client = TestClient(main.app, raise_server_exceptions=False)
            follow_up = restarted_client.post(
                "/ask",
                json={
                    "question": "Explain its types.",
                    "conversation_id": conversation_id,
                },
                headers=headers,
            )
            second_conversation = restarted_client.post(
                "/ask",
                json={"question": "How do I make soup?"},
                headers=headers,
            )
            final_follow_up = restarted_client.post(
                "/ask",
                json={
                    "question": "Give an example.",
                    "conversation_id": conversation_id,
                },
                headers=headers,
            )

            self.assertEqual(first_turn.status_code, 200)
            self.assertEqual(follow_up.status_code, 200)
            self.assertEqual(second_conversation.status_code, 200)
            self.assertEqual(final_follow_up.status_code, 200)
            self.assertEqual(
                follow_up.json()["conversation_id"],
                conversation_id,
            )

            first_follow_up_messages = [
                (message.role, message.parts[0].text)
                for message in generate.call_args_list[1].kwargs["contents"]
            ]
            self.assertEqual(
                first_follow_up_messages,
                [
                    ("user", "What is machine learning?"),
                    ("model", "Machine learning answer"),
                    ("user", "Explain its types."),
                ],
            )

            final_prompt_messages = [
                message.parts[0].text
                for message in generate.call_args_list[3].kwargs["contents"]
            ]
            self.assertEqual(
                final_prompt_messages,
                [
                    "What is machine learning?",
                    "Machine learning answer",
                    "Explain its types.",
                    "Types answer",
                    "Give an example.",
                ],
            )
            self.assertNotIn(
                "How do I make soup?",
                final_prompt_messages,
            )

            history = restarted_client.get(
                f"/conversations/{conversation_id}/messages",
                headers=headers,
            )
            self.assertEqual(
                [message["question"] for message in history.json()],
                [
                    "What is machine learning?",
                    "Explain its types.",
                    "Give an example.",
                ],
            )

        restarted_client.close()


if __name__ == "__main__":
    unittest.main()
