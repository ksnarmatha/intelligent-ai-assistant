import asyncio
import os
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from starlette.requests import Request

os.environ.setdefault("DB_USER", "test-user")
os.environ.setdefault("DB_PASSWORD", "test-password")
os.environ.setdefault("DB_HOST", "localhost")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test-database")
os.environ.setdefault("GEMINI_API_KEY", "test-api-key")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-with-more-than-thirty-two-bytes")
os.environ.setdefault("JWT_ALGORITHM", "HS256")

from app import main
from app.rate_limit import (
    ASK_DAILY_POLICY,
    ASK_MINUTE_POLICY,
    CONVERSATION_POLICY,
    LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX,
    LOGIN_ACCOUNT_POLICY,
    LOGIN_IP_POLICY,
    REGISTRATION_IP_POLICY,
    RateLimitService,
    get_client_ip,
    get_rate_limit_service,
    initialize_rate_limit_service,
    redis_supports_required_version,
)


class FakeLimiter:
    def __init__(self, *, allowed=True, reset=110, error=None):
        self.allowed = allowed
        self.reset = reset
        self.error = error
        self.calls = []

    def limit(self, identifier):
        self.calls.append(identifier)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(allowed=self.allowed, reset=self.reset)


def make_service(**overrides):
    redis_client = Mock()
    redis_client.eval.return_value = [1, 0]
    limiters = {
        "registration_ip_limiter": FakeLimiter(),
        "login_ip_limiter": FakeLimiter(),
        "ask_minute_limiter": FakeLimiter(),
        "ask_daily_limiter": FakeLimiter(),
        "conversation_limiter": FakeLimiter(),
        "redis_client": redis_client,
    }
    limiters.update(overrides)
    return RateLimitService(
        **limiters, email_hmac_key="test-rate-limit-hmac-secret-32-bytes"
    )


def make_request(headers=(), client=("198.51.100.20", 5000)):
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in headers
            ],
            "client": client,
            "server": ("example.com", 443),
        }
    )


class RateLimitServiceTests(unittest.TestCase):
    def test_policies_have_required_limits_and_distinct_prefixes(self):
        policies = (
            REGISTRATION_IP_POLICY,
            LOGIN_IP_POLICY,
            LOGIN_ACCOUNT_POLICY,
            ASK_MINUTE_POLICY,
            ASK_DAILY_POLICY,
            CONVERSATION_POLICY,
        )

        self.assertEqual(
            [(policy.max_requests, policy.window_seconds) for policy in policies],
            [
                (5, 3600),
                (20, 900),
                (20, 900),
                (10, 60),
                (100, 86400),
                (60, 60),
            ],
        )
        self.assertEqual(len({policy.prefix for policy in policies}), len(policies))
        self.assertEqual(
            LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX,
            "intelligent-ai-assistant:rate-limit:login-account-failure-counter:v2",
        )
        self.assertNotEqual(
            LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX,
            LOGIN_ACCOUNT_POLICY.prefix,
        )

    def test_vercel_client_ip_is_validated_from_platform_header(self):
        request = make_request(headers=(("x-forwarded-for", "203.0.113.7"),))

        with patch.dict(os.environ, {"VERCEL": "1"}):
            self.assertEqual(get_client_ip(request), "203.0.113.7")

    def test_vercel_missing_malformed_or_chained_ip_fails_closed(self):
        requests = (
            make_request(),
            make_request(headers=(("x-forwarded-for", "not-an-ip"),)),
            make_request(headers=(("x-forwarded-for", "203.0.113.7, 198.51.100.4"),)),
        )

        with patch.dict(os.environ, {"VERCEL": "1"}):
            for request in requests:
                with self.subTest(headers=request.headers):
                    with self.assertRaises(HTTPException) as raised:
                        get_client_ip(request)
                    self.assertEqual(raised.exception.status_code, 503)

    def test_non_vercel_ignores_forwarding_headers_and_uses_socket_peer(self):
        request = make_request(
            headers=(("x-forwarded-for", "203.0.113.7"),),
            client=("198.51.100.20", 5000),
        )

        with patch.dict(os.environ, {"VERCEL": ""}):
            self.assertEqual(get_client_ip(request), "198.51.100.20")

    def test_login_ip_denial_does_not_consume_account_limit(self):
        ip_limiter = FakeLimiter(allowed=False, reset=106)
        redis_client = Mock()
        service = make_service(login_ip_limiter=ip_limiter, redis_client=redis_client)
        request = make_request()

        with (
            patch.dict(os.environ, {"VERCEL": ""}),
            patch("app.rate_limit.time.time", return_value=100),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_login(request, " Alice@Example.COM ")

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(raised.exception.headers["Retry-After"], "7")
        self.assertEqual(ip_limiter.calls, ["198.51.100.20"])
        redis_client.eval.assert_not_called()

    def test_login_account_denial_rejects_after_ip_allows(self):
        ip_limiter = FakeLimiter(allowed=True)
        redis_client = Mock()
        redis_client.eval.return_value = [0, 12]
        service = make_service(
            login_ip_limiter=ip_limiter,
            redis_client=redis_client,
        )
        request = make_request()

        with (
            patch.dict(os.environ, {"VERCEL": ""}),
            patch("app.rate_limit.time.time", return_value=100),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_login(request, " Alice@Example.COM ")

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(raised.exception.headers["Retry-After"], "12")
        self.assertEqual(ip_limiter.calls, ["198.51.100.20"])
        redis_client.eval.assert_called_once()
        args = redis_client.eval.call_args.args
        self.assertEqual(args[2], ["20"])
        self.assertIn(LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX, args[1][0])
        self.assertIn("email-hmac:", args[1][0])
        self.assertNotIn("alice@example.com", args[1][0])
        self.assertEqual(
            service.account_identifier("ALICE@example.com"),
            service.account_identifier(" alice@EXAMPLE.com "),
        )

    def test_login_proceeds_when_ip_and_account_limits_allow(self):
        ip_limiter = FakeLimiter(allowed=True)
        redis_client = Mock()
        redis_client.eval.return_value = [1, 0]
        service = make_service(login_ip_limiter=ip_limiter, redis_client=redis_client)

        with patch.dict(os.environ, {"VERCEL": ""}):
            service.check_login(make_request(), "alice@example.com")

        self.assertEqual(ip_limiter.calls, ["198.51.100.20"])
        redis_client.eval.assert_called_once()

    def test_login_account_missing_redis_returns_generic_503(self):
        service = make_service(redis_client=None)

        with (
            patch.dict(os.environ, {"VERCEL": ""}),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_login(make_request(), "alice@example.com")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            "Rate limiting is temporarily unavailable.",
        )

    def test_login_account_redis_failure_returns_generic_503_without_details(self):
        redis_client = Mock()
        redis_client.eval.side_effect = RuntimeError("private redis detail")
        service = make_service(redis_client=redis_client)

        with (
            patch.dict(os.environ, {"VERCEL": ""}),
            self.assertLogs("app.rate_limit", level="ERROR") as captured,
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_login(make_request(), "alice@example.com")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertNotIn("private redis detail", "\n".join(captured.output))

    def test_login_account_result_containers_and_integer_types_are_exact(self):
        malformed_results = (
            [-1, 0],
            [1, 1],
            [0, True],
            [0, 12.0],
            [0, b"12"],
            [1, "0"],
            [1, 0, 0],
            {"decision": 1, "ttl": 0},
            None,
        )

        for malformed in malformed_results:
            with self.subTest(result=malformed):
                redis_client = Mock()
                redis_client.eval.return_value = malformed
                service = make_service(redis_client=redis_client)
                with (
                    patch.dict(os.environ, {"VERCEL": ""}),
                    self.assertRaises(HTTPException) as raised,
                ):
                    service.check_login(make_request(), "alice@example.com")
                self.assertEqual(raised.exception.status_code, 503)

    def test_login_account_result_container_subclasses_are_rejected(self):
        class ResultList(list):
            pass

        class ResultTuple(tuple):
            pass

        for malformed in (ResultList([1, 0]), ResultTuple((1, 0))):
            with self.subTest(result_type=type(malformed).__name__):
                redis_client = Mock()
                redis_client.eval.return_value = malformed
                service = make_service(redis_client=redis_client)
                with (
                    patch.dict(os.environ, {"VERCEL": ""}),
                    self.assertRaises(HTTPException) as raised,
                ):
                    service.check_login(make_request(), "alice@example.com")
                self.assertEqual(raised.exception.status_code, 503)

    def test_record_login_failure_evals_once_with_string_args(self):
        redis_client = Mock()
        redis_client.eval.return_value = ["9007199254740993", 899500]
        service = make_service(redis_client=redis_client)

        service.record_login_failure(make_request(), "alice@example.com")

        redis_client.eval.assert_called_once()
        args = redis_client.eval.call_args.args
        self.assertEqual(args[2], ["900"])
        self.assertEqual(args[2][0], "900")
        self.assertIn(LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX, args[1][0])
        self.assertNotIn("alice@example.com", args[1][0])

    def test_record_login_failure_rejects_malformed_results(self):
        count_values = (
            1,
            b"1",
            True,
            1.0,
            "",
            "0001",
            "9223372036854775808",
            "+1",
            " 1",
        )
        ttl_values = (0, -1, 900001, True, 1.0, b"100")

        for count in count_values:
            for ttl in (899,):
                with self.subTest(count=count, ttl=ttl):
                    redis_client = Mock()
                    redis_client.eval.return_value = [count, ttl]
                    service = make_service(redis_client=redis_client)
                    with self.assertRaises(HTTPException) as raised:
                        service.record_login_failure(
                            make_request(), "alice@example.com"
                        )
                    self.assertEqual(raised.exception.status_code, 503)

        for ttl in ttl_values:
            with self.subTest(ttl=ttl):
                redis_client = Mock()
                redis_client.eval.return_value = ["1", ttl]
                service = make_service(redis_client=redis_client)
                with self.assertRaises(HTTPException) as raised:
                    service.record_login_failure(make_request(), "alice@example.com")
                self.assertEqual(raised.exception.status_code, 503)

    def test_reset_login_failures_accepts_exact_integer_zero_or_one(self):
        for redis_result in (0, 1):
            with self.subTest(redis_result=redis_result):
                redis_client = Mock()
                redis_client.eval.return_value = redis_result
                service = make_service(redis_client=redis_client)

                service.reset_login_failures("alice@example.com")

                redis_client.eval.assert_called_once()
                args = redis_client.eval.call_args.args
                self.assertEqual(args[2], [])
                self.assertIn(LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX, args[1][0])
                self.assertIn("email-hmac:", args[1][0])
                self.assertNotIn("alice@example.com", args[1][0])

    def test_reset_login_failures_rejects_malformed_results(self):
        malformed_results = (
            None,
            True,
            0.0,
            2,
            -1,
            "0",
            b"1",
            [0],
            (1,),
        )

        for result in malformed_results:
            with self.subTest(result=result):
                redis_client = Mock()
                redis_client.eval.return_value = result
                service = make_service(redis_client=redis_client)

                with self.assertRaises(HTTPException) as raised:
                    service.reset_login_failures("alice@example.com")

                self.assertEqual(raised.exception.status_code, 503)

    def test_reset_login_failures_redis_error_returns_generic_503(self):
        redis_client = Mock()
        redis_client.eval.side_effect = RuntimeError("private redis detail")
        service = make_service(redis_client=redis_client)

        with (
            self.assertLogs("app.rate_limit", level="ERROR") as captured,
            self.assertRaises(HTTPException) as raised,
        ):
            service.reset_login_failures("alice@example.com")

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            "Rate limiting is temporarily unavailable.",
        )
        self.assertNotIn("private redis detail", "\n".join(captured.output))

    def test_reset_login_failures_missing_redis_returns_generic_503(self):
        service = make_service(redis_client=None)

        with self.assertRaises(HTTPException) as raised:
            service.reset_login_failures("alice@example.com")

        self.assertEqual(raised.exception.status_code, 503)

    def test_record_login_failure_result_container_subclasses_are_rejected(self):
        class ResultList(list):
            pass

        class ResultTuple(tuple):
            pass

        for malformed in (ResultList(["1", 899]), ResultTuple(("1", 899))):
            with self.subTest(result_type=type(malformed).__name__):
                redis_client = Mock()
                redis_client.eval.return_value = malformed
                service = make_service(redis_client=redis_client)
                with self.assertRaises(HTTPException) as raised:
                    service.record_login_failure(make_request(), "alice@example.com")
                self.assertEqual(raised.exception.status_code, 503)

    def test_failure_count_strings_around_precision_boundaries_are_validated(self):
        redis_client = Mock()
        for count in (
            "9007199254740991",
            "9007199254740992",
            "9007199254740993",
            "9223372036854775806",
            "9223372036854775807",
        ):
            with self.subTest(count=count):
                redis_client.eval.return_value = [count, 899000]
                service = make_service(redis_client=redis_client)
                service.record_login_failure(make_request(), "alice@example.com")

    def test_redis_version_requires_major_minor_and_patch(self):
        cases = {
            "5.9.14": False,
            "6.0.0": False,
            "6.0.1": True,
            "6.0.2": True,
            "7.4": True,
            "7.4.0": True,
            "not-a-version": False,
        }
        for version, expected in cases.items():
            with self.subTest(version=version):
                self.assertEqual(
                    redis_supports_required_version(version),
                    expected,
                )

    def test_ask_checks_minute_and_daily_limits_and_returns_retry_after(self):
        minute_limiter = FakeLimiter(allowed=True)
        daily_limiter = FakeLimiter(allowed=False, reset=111)
        service = make_service(
            ask_minute_limiter=minute_limiter,
            ask_daily_limiter=daily_limiter,
        )

        with (
            patch("app.rate_limit.time.time", return_value=100),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_ask(42)

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(raised.exception.headers["Retry-After"], "12")
        self.assertGreater(int(raised.exception.headers["Retry-After"]), 0)
        self.assertEqual(minute_limiter.calls, ["42"])
        self.assertEqual(daily_limiter.calls, ["42"])

    def test_ask_minute_denial_does_not_consume_daily_limit(self):
        minute_limiter = FakeLimiter(allowed=False, reset=106)
        daily_limiter = FakeLimiter(allowed=True)
        service = make_service(
            ask_minute_limiter=minute_limiter,
            ask_daily_limiter=daily_limiter,
        )

        with (
            patch("app.rate_limit.time.time", return_value=100),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_ask(42)

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(raised.exception.headers["Retry-After"], "7")
        self.assertGreater(int(raised.exception.headers["Retry-After"]), 0)
        self.assertEqual(minute_limiter.calls, ["42"])
        self.assertEqual(daily_limiter.calls, [])

    def test_conversation_limit_uses_authenticated_user_id(self):
        conversation_limiter = FakeLimiter()
        service = make_service(conversation_limiter=conversation_limiter)

        service.check_conversation(42)

        self.assertEqual(conversation_limiter.calls, ["42"])

    def test_conversation_limit_upstash_failure_returns_generic_503(self):
        conversation_limiter = FakeLimiter(error=RuntimeError("private redis detail"))
        service = make_service(conversation_limiter=conversation_limiter)

        with (
            self.assertLogs("app.rate_limit", level="ERROR") as captured,
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_conversation(42)

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            "Rate limiting is temporarily unavailable.",
        )
        self.assertNotIn("private redis detail", "\n".join(captured.output))

    def test_retry_after_is_at_least_one_second(self):
        service = make_service(
            ask_minute_limiter=FakeLimiter(allowed=False, reset=99.5),
        )

        with (
            patch("app.rate_limit.time.time", return_value=100),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_ask(42)

        self.assertEqual(raised.exception.headers["Retry-After"], "1")

    def test_retry_after_waits_past_exact_window_boundary(self):
        service = make_service(
            ask_minute_limiter=FakeLimiter(allowed=False, reset=110),
        )

        with (
            patch("app.rate_limit.time.time", return_value=100),
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_ask(42)

        self.assertEqual(raised.exception.headers["Retry-After"], "11")

    def test_upstash_failure_returns_generic_503_and_does_not_log_details(self):
        secret_detail = "redis-token-sensitive-detail"
        service = make_service(
            ask_daily_limiter=FakeLimiter(error=RuntimeError(secret_detail)),
        )

        with (
            self.assertLogs("app.rate_limit", level="ERROR") as captured,
            self.assertRaises(HTTPException) as raised,
        ):
            service.check_ask(42)

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            raised.exception.detail,
            "Rate limiting is temporarily unavailable.",
        )
        self.assertNotIn(secret_detail, "\n".join(captured.output))

    def test_missing_upstash_configuration_never_creates_a_local_bypass(self):
        environment = {
            "UPSTASH_REDIS_REST_URL": "",
            "UPSTASH_REDIS_REST_TOKEN": "",
        }
        with (
            patch("app.rate_limit._rate_limit_service", None),
            patch.dict(os.environ, environment),
            self.assertRaises(RuntimeError),
        ):
            initialize_rate_limit_service()

        with (
            patch("app.rate_limit._rate_limit_service", None),
            patch.dict(os.environ, environment),
            self.assertRaises(HTTPException) as raised,
        ):
            get_rate_limit_service()

        self.assertEqual(raised.exception.status_code, 503)

    def test_vercel_lifespan_fails_when_upstash_configuration_is_missing(self):
        async def enter_lifespan():
            async with main.lifespan(main.app):
                pass

        with (
            patch("app.rate_limit._rate_limit_service", None),
            patch.dict(
                os.environ,
                {
                    "VERCEL": "1",
                    "UPSTASH_REDIS_REST_URL": "",
                    "UPSTASH_REDIS_REST_TOKEN": "",
                },
            ),
            self.assertRaisesRegex(
                RuntimeError,
                "Upstash rate limiting could not be initialized.",
            ),
        ):
            asyncio.run(enter_lifespan())


class RateLimitInitializationTests(unittest.TestCase):
    def setUp(self):
        from app import rate_limit

        rate_limit._rate_limit_service = None

    def tearDown(self):
        from app import rate_limit

        rate_limit._rate_limit_service = None

    @staticmethod
    def _mock_upstash_modules():
        redis_module = ModuleType("upstash_redis")
        redis_module.Redis = Mock(name="Redis", return_value=object())

        ratelimit_module = ModuleType("upstash_ratelimit")
        ratelimit_module.Ratelimit = Mock(
            name="Ratelimit", side_effect=lambda **kwargs: FakeLimiter()
        )
        ratelimit_module.SlidingWindow = Mock(name="SlidingWindow")
        return {
            "upstash_redis": redis_module,
            "upstash_ratelimit": ratelimit_module,
        }

    def _assert_invalid_hmac_secret_is_rejected(self, environment, secret=None):
        modules = self._mock_upstash_modules()
        redis_token = environment["UPSTASH_REDIS_REST_TOKEN"]
        with (
            patch.dict(os.environ, environment, clear=True),
            patch.dict(sys.modules, modules),
            self.assertLogs("app.rate_limit", level="ERROR") as captured,
            self.assertRaises(RuntimeError) as raised,
        ):
            initialize_rate_limit_service()

        failure_text = str(raised.exception) + "\n" + "\n".join(captured.output)
        self.assertNotIn(redis_token, failure_text)
        if secret:
            self.assertNotIn(secret, failure_text)
        modules["upstash_redis"].Redis.assert_not_called()
        modules["upstash_ratelimit"].Ratelimit.assert_not_called()
        modules["upstash_ratelimit"].SlidingWindow.assert_not_called()

    def test_initializer_rejects_missing_email_hmac_secret_without_fallback(self):
        self._assert_invalid_hmac_secret_is_rejected(
            {
                "UPSTASH_REDIS_REST_URL": "https://redis.example.test",
                "UPSTASH_REDIS_REST_TOKEN": "redis-token-test-value",
            }
        )

    def test_initializer_rejects_empty_email_hmac_secret_without_fallback(self):
        self._assert_invalid_hmac_secret_is_rejected(
            {
                "UPSTASH_REDIS_REST_URL": "https://redis.example.test",
                "UPSTASH_REDIS_REST_TOKEN": "redis-token-test-value",
                "RATE_LIMIT_EMAIL_HMAC_SECRET": "",
            },
            secret="",
        )

    def test_initializer_rejects_short_email_hmac_secret_without_fallback(self):
        self._assert_invalid_hmac_secret_is_rejected(
            {
                "UPSTASH_REDIS_REST_URL": "https://redis.example.test",
                "UPSTASH_REDIS_REST_TOKEN": "redis-token-test-value",
                "RATE_LIMIT_EMAIL_HMAC_SECRET": "short-hmac-secret",
            },
            secret="short-hmac-secret",
        )

    def test_initializer_accepts_32_utf8_byte_email_hmac_secret(self):
        environment = {
            "UPSTASH_REDIS_REST_URL": "https://redis.example.test",
            "UPSTASH_REDIS_REST_TOKEN": "redis-token-test-value",
            "RATE_LIMIT_EMAIL_HMAC_SECRET": "é" * 16,
        }
        modules = self._mock_upstash_modules()

        with (
            patch.dict(os.environ, environment, clear=True),
            patch.dict(sys.modules, modules),
        ):
            service = initialize_rate_limit_service()

        self.assertEqual(len(environment["RATE_LIMIT_EMAIL_HMAC_SECRET"].encode()), 32)
        self.assertEqual(
            service._email_hmac_key,
            environment["RATE_LIMIT_EMAIL_HMAC_SECRET"].encode("utf-8"),
        )
        self.assertNotEqual(
            service._email_hmac_key,
            environment["UPSTASH_REDIS_REST_TOKEN"].encode("utf-8"),
        )
        modules["upstash_redis"].Redis.assert_called_once_with(
            url=environment["UPSTASH_REDIS_REST_URL"],
            token=environment["UPSTASH_REDIS_REST_TOKEN"],
            allow_telemetry=False,
        )
        self.assertEqual(modules["upstash_ratelimit"].Ratelimit.call_count, 5)


if __name__ == "__main__":
    unittest.main()
