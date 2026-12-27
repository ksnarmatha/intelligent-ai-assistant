import os
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

os.environ["GEMINI_API_KEY"] = "test-api-key"
os.environ["DB_USER"] = "test-user"
os.environ["DB_PASSWORD"] = "test-password"
os.environ["DB_HOST"] = "localhost"
os.environ["DB_PORT"] = "5432"
os.environ["DB_NAME"] = "test-database"

from fastapi.testclient import TestClient
from google.genai.errors import APIError
from httpx import TimeoutException, TransportError
from sqlalchemy.exc import IntegrityError, OperationalError

from app import main
from app.database import get_db
from app.models import Conversation, User
from app.security import get_current_active_user


class APIErrorHandlingTests(unittest.TestCase):
    def setUp(self):
        self.db = unittest.mock.MagicMock()

        def override_get_db():
            yield self.db

        main.app.dependency_overrides[get_db] = override_get_db
        main.app.dependency_overrides[get_current_active_user] = lambda: User(
            id=1,
            email="test@example.com",
            hashed_password="not-used",
            is_active=True,
        )
        self.db.flush.side_effect = lambda: setattr(
            self.db.add.call_args.args[0], "id", 1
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

    def test_blank_question_returns_422_without_calling_gemini(self):
        with patch.object(main.client.models, "generate_content") as generate:
            response = self.client.post("/ask", json={"question": "   "})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["success"], False)
        self.assertEqual(response.json()["error"]["code"], "validation_error")
        generate.assert_not_called()

    def test_validation_error_does_not_return_submitted_question(self):
        private_detail = "private-question-sentinel"
        response = self.client.post(
            "/ask", json={"question": private_detail + ("x" * 4000)}
        )

        self.assertEqual(response.status_code, 422)
        self.assertNotIn(private_detail, response.text)

    def test_malformed_json_returns_standard_validation_error(self):
        response = self.client.post(
            "/ask", content="{not-json", headers={"content-type": "application/json"}
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_gemini_rate_limit_returns_429(self):
        error = APIError(429, {"message": "rate limited"})

        with patch.object(main.client.models, "generate_content", side_effect=error):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 429)

    def test_gemini_server_error_returns_502(self):
        error = APIError(503, {"message": "provider unavailable"})

        with patch.object(main.client.models, "generate_content", side_effect=error):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "bad_gateway")

    def test_gemini_timeout_returns_504(self):
        with patch.object(
            main.client.models,
            "generate_content",
            side_effect=TimeoutException("timed out"),
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 504)

    def test_gemini_timeout_response_returns_504(self):
        error = APIError(504, {"message": "provider timed out"})

        with patch.object(main.client.models, "generate_content", side_effect=error):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 504)

    def test_gemini_transport_error_returns_503(self):
        with patch.object(
            main.client.models,
            "generate_content",
            side_effect=TransportError("connection failed"),
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 503)

    def test_empty_gemini_response_returns_502(self):
        with patch.object(
            main.client.models,
            "generate_content",
            return_value=SimpleNamespace(text=None),
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 502)

    def test_unexpected_gemini_response_format_returns_502(self):
        with patch.object(
            main.client.models,
            "generate_content",
            return_value=SimpleNamespace(),
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 502)

    def test_gemini_token_count_rate_limit_returns_429_without_generation(self):
        with (
            patch.object(
                main.client.models,
                "count_tokens",
                side_effect=APIError(429, {"message": "rate limited"}),
            ),
            patch.object(main.client.models, "generate_content") as generate,
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 429)
        generate.assert_not_called()

    def test_database_unavailable_rolls_back_and_returns_503(self):
        private_detail = "database-password-sentinel"
        self.db.commit.side_effect = OperationalError(
            "INSERT", {}, Exception(private_detail)
        )

        with (
            patch.object(
                main.client.models,
                "generate_content",
                return_value=SimpleNamespace(text="answer"),
            ),
            self.assertLogs("app.main", level="ERROR") as captured,
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 503)
        self.db.rollback.assert_called_once()
        self.assertNotIn(private_detail, "\n".join(captured.output))

    def test_database_integrity_error_returns_409(self):
        self.db.commit.side_effect = IntegrityError(
            "INSERT", {}, Exception("constraint violation")
        )

        with patch.object(
            main.client.models,
            "generate_content",
            return_value=SimpleNamespace(text="answer"),
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 409)
        self.db.rollback.assert_called_once()

    def test_successful_ask_keeps_existing_response_fields(self):
        with patch.object(
            main.client.models,
            "generate_content",
            return_value=SimpleNamespace(text="answer"),
        ):
            self.db.refresh.side_effect = lambda instance: setattr(
                instance, "created_at", datetime.now(UTC)
            )
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.json()),
            {"id", "conversation_id", "question", "answer", "created_at"},
        )
        self.assertEqual(response.json()["conversation_id"], response.json()["id"])

    def test_not_found_uses_standard_error_response(self):
        self.db.query.return_value.filter.return_value.first.return_value = None

        response = self.client.get("/conversations/123")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {
                "success": False,
                "error": {"code": "not_found", "message": "Conversation not found"},
            },
        )

    def test_get_conversations_returns_paginated_records(self):
        conversation = Conversation(
            id=1,
            question="question",
            answer="answer",
            created_at=datetime.now(UTC),
        )
        query = self.db.query.return_value
        query.filter.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            conversation
        ]

        response = self.client.get("/conversations?skip=1&limit=2")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["id"], 1)
        query.filter.return_value.order_by.return_value.offset.assert_called_once_with(
            1
        )
        query.filter.return_value.order_by.return_value.offset.return_value.limit.assert_called_once_with(
            2
        )

    def test_invalid_pagination_returns_422(self):
        for query in ("skip=-1", "limit=0", "limit=101"):
            with self.subTest(query=query):
                response = self.client.get(f"/conversations?{query}")

                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_get_conversation_returns_existing_record(self):
        conversation = Conversation(
            id=7,
            question="question",
            answer="answer",
            created_at=datetime.now(UTC),
        )
        self.db.query.return_value.filter.return_value.first.return_value = conversation

        response = self.client.get("/conversations/7")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], 7)
        self.assertEqual(response.json()["question"], "question")

    def test_delete_conversation_preserves_success_response(self):
        conversation = Conversation(
            id=7,
            question="question",
            answer="answer",
            created_at=datetime.now(UTC),
        )
        self.db.query.return_value.filter.return_value.first.return_value = conversation

        response = self.client.delete("/conversations/7")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"message": "Conversation deleted successfully", "id": 7}
        )
        self.db.delete.assert_called_once_with(conversation)
        self.db.commit.assert_called_once()

    def test_read_query_database_error_returns_standard_error(self):
        private_detail = "read-query-detail"
        self.db.query.side_effect = OperationalError(
            "SELECT", {}, Exception(private_detail)
        )

        response = self.client.get("/conversations")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "service_unavailable")
        self.assertNotIn(private_detail, response.text)
        self.db.rollback.assert_called_once()

    def test_global_database_handler_returns_standard_response(self):
        private_detail = "private-database-detail"

        def failing_get_db():
            raise OperationalError("SELECT", {}, Exception(private_detail))
            yield

        main.app.dependency_overrides[get_db] = failing_get_db
        response = self.client.get("/conversations")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "database_unavailable")
        self.assertNotIn(private_detail, response.text)

    def test_global_exception_handler_hides_internal_details(self):
        private_detail = "private-internal-detail"

        def failing_get_db():
            raise RuntimeError(private_detail)
            yield

        main.app.dependency_overrides[get_db] = failing_get_db
        response = self.client.get("/conversations")

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "internal_error")
        self.assertNotIn(private_detail, response.text)

    def test_unexpected_gemini_error_log_includes_traceback(self):
        private_detail = "sensitive-provider-detail"

        with (
            patch.object(
                main.client.models,
                "generate_content",
                side_effect=RuntimeError(private_detail),
            ),
            self.assertLogs("app.main", level="ERROR") as captured,
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "internal_error")
        self.assertIn(private_detail, "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
