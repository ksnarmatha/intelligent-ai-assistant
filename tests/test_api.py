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
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-with-more-than-thirty-two-bytes")

from fastapi.testclient import TestClient
from google.genai.errors import APIError
from httpx import TimeoutException, TransportError
from sqlalchemy.exc import IntegrityError, OperationalError

from app import main
from app.database import get_db
from app.models import Conversation, User
from app.rate_limit import RateLimitService, get_rate_limit_service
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
        self.rate_limit_events = []
        self.rate_limits = unittest.mock.MagicMock()
        self.rate_limits.check_registration.side_effect = lambda request: None
        self.rate_limits.check_login.side_effect = lambda request, email: None
        self.rate_limits.check_ask.side_effect = lambda user_id: (
            self.rate_limit_events.append("rate_limit")
        )
        self.rate_limits.check_conversation.side_effect = lambda user_id: (
            self.rate_limit_events.append("conversation_rate_limit")
        )
        main.app.dependency_overrides[get_rate_limit_service] = lambda: self.rate_limits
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

    def test_ask_rate_limit_runs_after_auth_before_gemini_and_database_write(self):
        events = self.rate_limit_events

        def authenticate():
            events.append("authentication")
            return User(
                id=1,
                email="test@example.com",
                hashed_password="not-used",
                is_active=True,
            )

        main.app.dependency_overrides[get_current_active_user] = authenticate
        self.rate_limits.check_ask.side_effect = lambda user_id: events.append(
            "rate_limit"
        )
        self.db.add.side_effect = lambda instance: events.append("database_write")
        self.db.refresh.side_effect = lambda instance: setattr(
            instance, "created_at", datetime.now(UTC)
        )

        def count_tokens(*args, **kwargs):
            events.append("token_count")
            return SimpleNamespace(total_tokens=100)

        def generate_content(*args, **kwargs):
            events.append("generate")
            return SimpleNamespace(text="answer")

        with (
            patch.object(main.client.models, "count_tokens", side_effect=count_tokens),
            patch.object(
                main.client.models, "generate_content", side_effect=generate_content
            ),
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 200)
        self.assertLess(events.index("authentication"), events.index("rate_limit"))
        self.assertLess(events.index("rate_limit"), events.index("token_count"))
        self.assertLess(events.index("token_count"), events.index("generate"))
        self.assertLess(events.index("generate"), events.index("database_write"))

    def test_ask_rate_limit_denial_prevents_gemini_and_database_work(self):
        def deny_ask(user_id):
            from fastapi import HTTPException

            raise HTTPException(
                status_code=429,
                detail="Too many requests.",
                headers={"Retry-After": "5"},
            )

        self.rate_limits.check_ask.side_effect = deny_ask

        with (
            patch.object(main.client.models, "count_tokens") as count_tokens,
            patch.object(main.client.models, "generate_content") as generate,
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "5")
        count_tokens.assert_not_called()
        generate.assert_not_called()
        self.db.add.assert_not_called()

    def test_upstash_failure_returns_503_without_gemini_or_database_work(self):
        private_detail = "private-upstash-error"

        def fail_limit(identifier):
            raise RuntimeError(private_detail)

        failing_limiter = SimpleNamespace(limit=fail_limit)
        rate_limits = RateLimitService(
            registration_ip_limiter=failing_limiter,
            login_ip_limiter=failing_limiter,
            ask_minute_limiter=failing_limiter,
            ask_daily_limiter=failing_limiter,
            conversation_limiter=failing_limiter,
            email_hmac_key="test-rate-limit-hmac-secret-32-bytes",
            redis_client=None,
        )
        main.app.dependency_overrides[get_rate_limit_service] = lambda: rate_limits

        with (
            self.assertLogs("app.rate_limit", level="ERROR") as captured,
            patch.object(main.client.models, "count_tokens") as count_tokens,
            patch.object(main.client.models, "generate_content") as generate,
        ):
            response = self.client.post("/ask", json={"question": "hello"})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["error"]["message"],
            "Rate limiting is temporarily unavailable.",
        )
        self.assertNotIn(private_detail, "\n".join(captured.output))
        count_tokens.assert_not_called()
        generate.assert_not_called()
        self.db.add.assert_not_called()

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

    def test_health_endpoint_checks_database_and_returns_readiness(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.db.execute.assert_called_once()

    def test_health_endpoint_reports_database_unavailability(self):
        self.db.execute.side_effect = OperationalError(
            "SELECT", {}, Exception("private-database-detail")
        )

        with self.assertLogs("app.main", level="ERROR") as captured:
            response = self.client.get("/health")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "database_unavailable")
        self.assertNotIn("private-database-detail", "\n".join(captured.output))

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

    def test_conversation_endpoints_share_quota_and_reject_request_61(self):
        class SixtyRequestLimiter:
            def __init__(self):
                self.calls = []

            def limit(self, identifier):
                self.calls.append(identifier)
                return SimpleNamespace(
                    allowed=len(self.calls) <= 60,
                    reset=160,
                )

        conversation_limiter = SixtyRequestLimiter()
        allow_all = SimpleNamespace(
            limit=lambda identifier: SimpleNamespace(allowed=True, reset=160)
        )
        rate_limits = RateLimitService(
            registration_ip_limiter=allow_all,
            login_ip_limiter=allow_all,
            ask_minute_limiter=allow_all,
            ask_daily_limiter=allow_all,
            conversation_limiter=conversation_limiter,
            email_hmac_key="test-rate-limit-hmac-secret-32-bytes",
            redis_client=None,
        )
        main.app.dependency_overrides[get_rate_limit_service] = lambda: rate_limits

        conversation = Conversation(
            id=7,
            conversation_id=7,
            question="question",
            answer="answer",
            created_at=datetime.now(UTC),
        )
        query = self.db.query.return_value
        query.filter.return_value.first.return_value = conversation
        query.filter.return_value.order_by.return_value.all.return_value = [
            conversation
        ]
        query.filter.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []

        endpoints = (
            ("GET", "/conversations"),
            ("GET", "/conversations/7"),
            ("GET", "/conversations/7/messages"),
            ("DELETE", "/conversations/7"),
        )
        with patch("app.rate_limit.time.time", return_value=100):
            for index in range(60):
                method, path = endpoints[index % len(endpoints)]
                with self.subTest(request_number=index + 1, method=method, path=path):
                    response = self.client.request(method, path)
                    self.assertEqual(response.status_code, 200)

            method, path = endpoints[0]
            response = self.client.request(method, path)

        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response.headers["retry-after"]), 0)
        self.assertEqual(conversation_limiter.calls, ["1"] * 61)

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
            conversation_id=7,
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

    def test_unexpected_gemini_error_log_excludes_exception_details(self):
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
        self.assertNotIn(private_detail, "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
