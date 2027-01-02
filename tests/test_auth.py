import os
import runpy
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

os.environ.setdefault("GEMINI_API_KEY", "test-api-key")
os.environ.setdefault("DB_USER", "test-user")
os.environ.setdefault("DB_PASSWORD", "test-password")
os.environ.setdefault("DB_HOST", "localhost")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test-database")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-with-more-than-thirty-two-bytes")
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "30")

import jwt
from fastapi.testclient import TestClient

from app import main, security
from app.database import get_db
from app.models import Conversation, User
from app.rate_limit import get_rate_limit_service
from app.security import (
    JWT_ALGORITHM,
    _get_jwt_secret,
    create_access_token,
    get_current_active_user,
    hash_password,
    verify_password,
)


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.user_query = MagicMock()
        self.conversation_query = MagicMock()
        self.db.query.side_effect = lambda model: (
            self.user_query if model is User else self.conversation_query
        )

        def override_get_db():
            yield self.db

        main.app.dependency_overrides[get_db] = override_get_db
        self.rate_limit_events = []
        self.rate_limits = SimpleNamespace(
            check_registration=lambda request: self.rate_limit_events.append(
                "rate_limit"
            ),
            check_login=lambda request, email: self.rate_limit_events.append(
                "rate_limit"
            ),
            record_login_failure=lambda http_request, email: (
                self.rate_limit_events.append("login_failure")
            ),
            reset_login_failures=lambda email: self.rate_limit_events.append(
                "reset_login_failures"
            ),
            check_ask=lambda user_id: self.rate_limit_events.append("rate_limit"),
            check_conversation=lambda user_id: self.rate_limit_events.append(
                "conversation_rate_limit"
            ),
        )
        main.app.dependency_overrides[get_rate_limit_service] = lambda: self.rate_limits
        self.db.flush.side_effect = lambda: setattr(
            self.db.add.call_args.args[0], "id", 31
        )
        self.db.refresh.side_effect = lambda conversation: setattr(
            conversation, "created_at", datetime.now(UTC)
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

    def make_user(self, user_id=7, email="alice@example.com", active=True):
        return User(
            id=user_id,
            email=email,
            hashed_password=hash_password("correct-password"),
            is_active=active,
        )

    def auth_headers(self, user_id=7):
        return {"Authorization": f"Bearer {create_access_token({'sub': str(user_id)})}"}

    def test_registration_rate_limit_runs_before_database_and_password_hashing(self):
        events = self.rate_limit_events
        self.user_query.filter.return_value.first.return_value = None
        self.db.query.side_effect = lambda model: (
            events.append("database"),
            self.user_query,
        )[1]
        self.db.refresh.side_effect = lambda user: setattr(user, "id", 21)
        self.rate_limits.check_registration = lambda request: events.append(
            "rate_limit"
        )

        with patch(
            "app.main.hash_password",
            side_effect=lambda password: events.append("hash") or "hashed-password",
        ):
            response = self.client.post(
                "/auth/register",
                json={
                    "email": "alice@example.com",
                    "password": "correct-password",
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(events[:3], ["rate_limit", "database", "hash"])

    def test_registration_rate_limit_denial_prevents_database_and_hashing(self):
        def deny_registration(request):
            raise HTTPException(
                status_code=429,
                detail="Too many requests.",
                headers={"Retry-After": "12"},
            )

        self.rate_limits.check_registration = deny_registration

        with patch("app.main.hash_password") as hash_password:
            response = self.client.post(
                "/auth/register",
                json={
                    "email": "alice@example.com",
                    "password": "correct-password",
                },
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "12")
        self.db.query.assert_not_called()
        hash_password.assert_not_called()

    def test_login_rate_limit_and_reset_run_in_required_order(self):
        events = self.rate_limit_events
        self.user_query.filter.return_value.first.return_value = self.make_user()
        self.db.query.side_effect = lambda model: (
            events.append("database"),
            self.user_query,
        )[1]
        self.rate_limits.check_login = lambda request, email: events.append(
            "rate_limit"
        )

        with (
            patch(
                "app.main.verify_password",
                side_effect=lambda password, hashed: events.append("verify") or True,
            ),
            patch(
                "app.main.create_access_token",
                side_effect=lambda data: events.append("create_token") or "test-token",
            ),
        ):
            response = self.client.post(
                "/auth/login",
                json={
                    "email": "alice@example.com",
                    "password": "correct-password",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            events,
            [
                "rate_limit",
                "database",
                "verify",
                "reset_login_failures",
                "create_token",
            ],
        )

    def test_login_rate_limit_denial_prevents_database_and_password_verification(self):
        def deny_login(request, email):
            raise HTTPException(
                status_code=429,
                detail="Too many requests.",
                headers={"Retry-After": "9"},
            )

        self.rate_limits.check_login = deny_login

        with patch("app.main.verify_password") as verify_password:
            response = self.client.post(
                "/auth/login",
                json={
                    "email": "alice@example.com",
                    "password": "correct-password",
                },
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "9")
        self.db.query.assert_not_called()
        verify_password.assert_not_called()

    def test_registration_creates_normalized_user_with_hashed_password(self):
        self.user_query.filter.return_value.first.return_value = None
        self.db.refresh.side_effect = lambda user: setattr(user, "id", 21)

        response = self.client.post(
            "/auth/register",
            json={"email": " Alice@Example.COM ", "password": "correct-password"},
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.json(),
            {"id": 21, "email": "alice@example.com", "is_active": True},
        )
        self.assertNotIn("hashed_password", response.json())
        saved_user = self.db.add.call_args.args[0]
        self.assertEqual(saved_user.email, "alice@example.com")
        self.assertNotEqual(saved_user.hashed_password, "correct-password")
        self.assertTrue(verify_password("correct-password", saved_user.hashed_password))

    def test_registration_rejects_invalid_email(self):
        response = self.client.post(
            "/auth/register",
            json={"email": "not-an-email", "password": "correct-password"},
        )

        self.assertEqual(response.status_code, 422)

    def test_registration_rejects_short_password(self):
        response = self.client.post(
            "/auth/register",
            json={"email": "alice@example.com", "password": "short"},
        )

        self.assertEqual(response.status_code, 422)

    def test_registration_rejects_duplicate_email(self):
        self.user_query.filter.return_value.first.return_value = self.make_user()

        response = self.client.post(
            "/auth/register",
            json={"email": "alice@example.com", "password": "correct-password"},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.db.add.call_count, 0)

    def test_duplicate_registration_race_returns_conflict(self):
        from sqlalchemy.exc import IntegrityError

        self.user_query.filter.return_value.first.return_value = None
        self.db.commit.side_effect = IntegrityError("INSERT", {}, Exception())

        response = self.client.post(
            "/auth/register",
            json={"email": "alice@example.com", "password": "correct-password"},
        )

        self.assertEqual(response.status_code, 409)
        self.db.rollback.assert_called_once()

    def test_login_returns_bearer_token_for_valid_credentials(self):
        user = self.make_user()
        self.user_query.filter.return_value.first.return_value = user

        response = self.client.post(
            "/auth/login",
            json={"email": " ALICE@EXAMPLE.COM ", "password": "correct-password"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token_type"], "bearer")
        claims = jwt.decode(
            response.json()["access_token"],
            _get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
        )
        self.assertEqual(claims["sub"], str(user.id))
        self.assertIn("exp", claims)
        self.assertNotIn("login_failure", self.rate_limit_events)
        self.assertIn("reset_login_failures", self.rate_limit_events)

    def test_login_uses_same_error_for_unknown_email_and_wrong_password(self):
        self.user_query.filter.return_value.first.return_value = None
        unknown_response = self.client.post(
            "/auth/login",
            json={"email": "unknown@example.com", "password": "correct-password"},
        )

        self.user_query.filter.return_value.first.return_value = self.make_user()
        wrong_password_response = self.client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "wrong-password"},
        )

        self.assertEqual(unknown_response.status_code, 401)
        self.assertEqual(wrong_password_response.status_code, 401)
        self.assertEqual(
            unknown_response.json()["error"]["message"],
            wrong_password_response.json()["error"]["message"],
        )
        self.assertEqual(
            self.rate_limit_events.count("login_failure"),
            2,
        )
        self.assertNotIn("reset_login_failures", self.rate_limit_events)

    def test_inactive_account_cannot_log_in(self):
        self.user_query.filter.return_value.first.return_value = self.make_user(
            active=False
        )

        response = self.client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "correct-password"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json()["error"]["message"], "Invalid email or password."
        )
        self.assertEqual(
            self.rate_limit_events.count("login_failure"),
            1,
        )
        self.assertNotIn("reset_login_failures", self.rate_limit_events)

    def test_login_reset_failure_returns_generic_503_without_jwt(self):
        self.user_query.filter.return_value.first.return_value = self.make_user()

        def fail_reset(email):
            raise HTTPException(
                status_code=503,
                detail="Rate limiting is temporarily unavailable.",
            )

        self.rate_limits.reset_login_failures = fail_reset

        with patch("app.main.create_access_token") as create_access_token:
            response = self.client.post(
                "/auth/login",
                json={
                    "email": "alice@example.com",
                    "password": "correct-password",
                },
            )

        self.assertEqual(response.status_code, 503)
        create_access_token.assert_not_called()

    def test_login_redis_recording_failure_returns_generic_503(self):
        self.user_query.filter.return_value.first.return_value = None

        def fail_record(http_request, email):
            raise HTTPException(
                status_code=503,
                detail="Rate limiting is temporarily unavailable.",
            )

        self.rate_limits.record_login_failure = fail_record

        response = self.client.post(
            "/auth/login",
            json={
                "email": "unknown@example.com",
                "password": "correct-password",
            },
        )

        self.assertEqual(response.status_code, 503)

    def test_valid_jwt_authenticates_user(self):
        user = self.make_user()
        self.user_query.filter.return_value.first.return_value = user

        authenticated = get_current_active_user(
            credentials=SimpleNamespace(
                scheme="Bearer",
                credentials=create_access_token({"sub": str(user.id)}),
            ),
            db=self.db,
        )

        self.assertIs(authenticated, user)

    def test_jwt_creation_fails_when_secret_is_missing(self):
        with (
            patch("app.security.JWT_SECRET_KEY", None),
            self.assertRaisesRegex(RuntimeError, "JWT_SECRET_KEY"),
        ):
            create_access_token({"sub": "7"})

    def load_security_with_environment(self, environment):
        with (
            patch("dotenv.load_dotenv"),
            patch.dict(os.environ, environment, clear=True),
        ):
            return runpy.run_path(security.__file__)

    def test_jwt_secret_is_required_at_startup(self):
        environment = os.environ.copy()
        environment.pop("JWT_SECRET_KEY", None)

        with self.assertRaisesRegex(
            RuntimeError, "JWT_SECRET_KEY environment variable is required"
        ):
            self.load_security_with_environment(environment)

    def test_jwt_secret_shorter_than_32_utf8_bytes_is_rejected(self):
        environment = os.environ.copy()
        environment["JWT_SECRET_KEY"] = "x" * 31

        with self.assertRaisesRegex(
            RuntimeError, "JWT_SECRET_KEY must be at least 32 bytes"
        ):
            self.load_security_with_environment(environment)

    def test_jwt_secret_of_32_utf8_bytes_is_accepted(self):
        environment = os.environ.copy()
        environment["JWT_SECRET_KEY"] = "é" * 16
        environment["JWT_ALGORITHM"] = "HS256"

        settings = self.load_security_with_environment(environment)

        self.assertEqual(settings["JWT_ALGORITHM"], "HS256")

    def test_unsupported_jwt_algorithm_is_rejected_at_startup(self):
        environment = os.environ.copy()
        environment["JWT_SECRET_KEY"] = "x" * 32
        environment["JWT_ALGORITHM"] = "HS512"

        with self.assertRaisesRegex(RuntimeError, "JWT_ALGORITHM must be HS256"):
            self.load_security_with_environment(environment)

    def test_jwt_expiry_setting_prefers_new_name_and_supports_legacy_name(self):
        environment = os.environ.copy()
        environment["JWT_ACCESS_TOKEN_EXPIRE_MINUTES"] = "45"
        environment["ACCESS_TOKEN_EXPIRE_MINUTES"] = "12"

        with patch.dict(os.environ, environment, clear=True):
            settings = runpy.run_path(security.__file__)

        self.assertEqual(settings["ACCESS_TOKEN_EXPIRE_MINUTES"], 45)

        environment.pop("JWT_ACCESS_TOKEN_EXPIRE_MINUTES")
        with patch.dict(os.environ, environment, clear=True):
            settings = runpy.run_path(security.__file__)

        self.assertEqual(settings["ACCESS_TOKEN_EXPIRE_MINUTES"], 12)

    def test_missing_invalid_expired_and_malformed_tokens_are_rejected(self):
        expired_token = jwt.encode(
            {
                "sub": "7",
                "exp": datetime.now(UTC) - timedelta(minutes=1),
            },
            _get_jwt_secret(),
            algorithm=JWT_ALGORITHM,
        )
        invalid_token = jwt.encode(
            {"sub": "7", "exp": datetime.now(UTC) + timedelta(minutes=5)},
            "a-different-secret-key-long-enough-for-hs256",
            algorithm=JWT_ALGORITHM,
        )
        test_tokens = (
            None,
            "not-a-jwt",
            expired_token,
            invalid_token,
        )

        for token in test_tokens:
            with self.subTest(token="missing" if token is None else "invalid"):
                credentials = (
                    None
                    if token is None
                    else SimpleNamespace(scheme="Bearer", credentials=token)
                )
                with self.assertRaises(HTTPException) as raised:
                    get_current_active_user(credentials=credentials, db=self.db)
                self.assertEqual(getattr(raised.exception, "status_code", None), 401)

    def test_non_bearer_authentication_is_rejected(self):
        with self.assertRaises(HTTPException) as raised:
            get_current_active_user(
                credentials=SimpleNamespace(
                    scheme="Basic",
                    credentials="not-a-bearer-token",
                ),
                db=self.db,
            )

        self.assertEqual(getattr(raised.exception, "status_code", None), 401)

    def test_inactive_user_token_is_rejected(self):
        self.user_query.filter.return_value.first.return_value = self.make_user(
            active=False
        )

        response = self.client.get("/conversations", headers=self.auth_headers())

        self.assertEqual(response.status_code, 401)

    def test_missing_token_rejected_by_all_protected_endpoints(self):
        paths = (
            ("POST", "/ask", {"question": "hello"}),
            ("GET", "/conversations", None),
            ("GET", "/conversations/7", None),
            ("DELETE", "/conversations/7", None),
        )

        for method, path, body in paths:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path, json=body)
                self.assertEqual(response.status_code, 401)

        self.db.query.assert_not_called()

    def test_protected_api_rejects_expired_malformed_and_invalid_tokens(self):
        expired = jwt.encode(
            {"sub": "7", "exp": datetime.now(UTC) - timedelta(seconds=1)},
            _get_jwt_secret(),
            algorithm=JWT_ALGORITHM,
        )
        tokens = (expired, "malformed", "bad.signature.value")

        for token in tokens:
            with self.subTest(token="invalid"):
                response = self.client.get(
                    "/conversations",
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(response.status_code, 401)

        self.db.query.assert_not_called()

    def test_ask_saves_conversation_for_authenticated_user(self):
        user = self.make_user(user_id=14)
        self.user_query.filter.return_value.first.return_value = user
        self.db.refresh.side_effect = lambda conversation: (
            setattr(conversation, "id", 31),
            setattr(conversation, "created_at", datetime.now(UTC)),
        )

        with patch.object(
            main.client.models,
            "generate_content",
            return_value=SimpleNamespace(text="answer"),
        ):
            response = self.client.post(
                "/ask",
                json={"question": "hello"},
                headers=self.auth_headers(user_id=user.id),
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.db.add.call_args.args[0].user_id, user.id)
        self.assertEqual(
            self.db.add.call_args.args[0].conversation_id,
            self.db.add.call_args.args[0].id,
        )
        self.assertNotIn("user_id", response.json())
        self.assertEqual(
            response.json()["conversation_id"], self.db.add.call_args.args[0].id
        )

    def test_conversation_list_is_filtered_for_authenticated_user(self):
        user = self.make_user(user_id=14)
        self.user_query.filter.return_value.first.return_value = user
        conversation = Conversation(
            id=31,
            question="question",
            answer="answer",
            user_id=user.id,
            created_at=datetime.now(UTC),
        )
        query = self.conversation_query
        query.filter.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            conversation
        ]

        response = self.client.get(
            "/conversations",
            headers=self.auth_headers(user_id=user.id),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()], [31])
        ownership_filter = query.filter.call_args.args[0]
        self.assertEqual(ownership_filter.right.value, user.id)

    def test_user_cannot_read_or_delete_another_users_conversation(self):
        user = self.make_user(user_id=14)
        self.user_query.filter.return_value.first.return_value = user
        self.conversation_query.filter.return_value.first.return_value = None

        read_response = self.client.get(
            "/conversations/31",
            headers=self.auth_headers(user_id=user.id),
        )
        delete_response = self.client.delete(
            "/conversations/31",
            headers=self.auth_headers(user_id=user.id),
        )

        self.assertEqual(read_response.status_code, 404)
        self.assertEqual(delete_response.status_code, 404)
        self.db.delete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
