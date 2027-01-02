import os
import unittest
import uuid

os.environ.setdefault("GEMINI_API_KEY", "test-api-key")
os.environ.setdefault("DB_USER", "test-user")
os.environ.setdefault("DB_PASSWORD", "test-password")
os.environ.setdefault("DB_HOST", "localhost")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "test-database")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-with-more-than-thirty-two-bytes")
os.environ.setdefault("JWT_ALGORITHM", "HS256")

try:
    import redis
except ImportError:
    redis = None

from app.rate_limit import (
    LOGIN_ACCOUNT_CHECK_SCRIPT,
    LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX,
    LOGIN_FAILURE_RECORD_SCRIPT,
    LOGIN_FAILURE_RESET_SCRIPT,
    redis_supports_required_version,
)


@unittest.skipUnless(
    redis is not None and os.getenv("REDIS_TEST_URL"),
    "Redis integration dependencies or REDIS_TEST_URL are not configured",
)
class LoginFailureRedisIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.redis = redis.Redis.from_url(
            os.environ["REDIS_TEST_URL"],
            decode_responses=True,
        )
        cls.redis.ping()

        version = cls.redis.info("server")["redis_version"]
        if not redis_supports_required_version(version):
            raise unittest.SkipTest("Redis 6.0.1 or newer is required")

    def setUp(self):
        suffix = uuid.uuid4().hex
        self.account_key = f"{LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX}:email-hmac:{suffix}"
        self.old_key = (
            f"intelligent-ai-assistant:rate-limit:login-account:v1:email-hmac:{suffix}"
        )

    def tearDown(self):
        self.redis.delete(self.account_key, self.old_key)

    def test_reset_existing_failure_counter(self):
        self.redis.set(self.account_key, "5")
        self.redis.pexpire(self.account_key, 900000)

        result = self.redis.eval(
            LOGIN_FAILURE_RESET_SCRIPT,
            1,
            self.account_key,
        )

        self.assertEqual(result, 1)
        self.assertIsNone(self.redis.get(self.account_key))

    def test_reset_missing_failure_counter(self):
        result = self.redis.eval(
            LOGIN_FAILURE_RESET_SCRIPT,
            1,
            self.account_key,
        )

        self.assertEqual(result, 0)
        self.assertIsNone(self.redis.get(self.account_key))

    def test_missing_key_allows_authentication(self):
        result = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )
        self.assertEqual(result, [1, 0])

    def test_count_19_allows_and_count_20_denies(self):
        self.redis.set(self.account_key, "19")
        self.redis.pexpire(self.account_key, 900000)

        allowed = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )
        self.assertEqual(allowed, [1, 0])

        self.redis.set(self.account_key, "20")
        self.redis.pexpire(self.account_key, 900000)
        denied = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )
        self.assertEqual(type(denied), list)
        self.assertEqual(len(denied), 2)
        self.assertEqual(denied[0], 0)
        self.assertGreaterEqual(denied[1], 1)
        self.assertLessEqual(denied[1], 900)

    def test_persistent_counter_fails_closed(self):
        self.redis.set(self.account_key, "19")

        result = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )
        self.assertEqual(result, [-1, 0])

    def test_pttl_negative_and_malformed_values_fail_closed(self):
        self.redis.set(self.account_key, "19")
        self.redis.pexpire(self.account_key, 900000)
        self.redis.persist(self.account_key)

        result = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )
        self.assertEqual(result, [-1, 0])

        self.redis.set(self.account_key, "not-a-counter")
        self.redis.pexpire(self.account_key, 900000)
        result = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )
        self.assertEqual(result, [-1, 0])

    def test_exact_count_around_2_to_53(self):
        cases = (
            ("9007199254740991", "9007199254740992"),
            ("9007199254740992", "9007199254740993"),
        )
        for initial, expected in cases:
            with self.subTest(initial=initial):
                self.redis.set(self.account_key, initial)
                self.redis.pexpire(self.account_key, 900000)

                result = self.redis.eval(
                    LOGIN_FAILURE_RECORD_SCRIPT,
                    1,
                    self.account_key,
                    "900",
                )

                self.assertEqual(type(result), list)
                self.assertEqual(len(result), 2)
                self.assertEqual(type(result[0]), str)
                self.assertEqual(result[0], expected)
                self.assertEqual(type(result[1]), int)
                self.assertGreater(result[1], 0)
                self.assertLessEqual(result[1], 900000)

    def test_signed_maximum_is_preexisting_counter_state(self):
        self.redis.set(self.account_key, "9223372036854775807")
        self.redis.pexpire(self.account_key, 900000)

        result = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )

        self.assertEqual(type(result), list)
        self.assertEqual(result[0], 0)
        self.assertGreater(result[1], 0)

    def test_signed_maximum_overflow_is_fail_closed(self):
        self.redis.set(self.account_key, "9223372036854775807")
        self.redis.pexpire(self.account_key, 900000)

        result = self.redis.eval(
            LOGIN_FAILURE_RECORD_SCRIPT,
            1,
            self.account_key,
            "900",
        )

        self.assertEqual(result, [-1, 0])
        self.assertEqual(
            self.redis.get(self.account_key),
            "9223372036854775807",
        )

    def test_first_failure_sets_fixed_ttl(self):
        first = self.redis.eval(
            LOGIN_FAILURE_RECORD_SCRIPT,
            1,
            self.account_key,
            "900",
        )
        self.assertEqual(first[0], "1")
        self.assertGreater(first[1], 899000)
        self.assertLessEqual(first[1], 900000)

        ttl_before = self.redis.pttl(self.account_key)
        second = self.redis.eval(
            LOGIN_FAILURE_RECORD_SCRIPT,
            1,
            self.account_key,
            "900",
        )
        ttl_after = self.redis.pttl(self.account_key)

        self.assertEqual(second[0], "2")
        self.assertLessEqual(ttl_after, ttl_before)
        self.assertGreater(ttl_after, 0)

    def test_wrong_type_incr_fails_closed(self):
        self.redis.set(self.account_key, "not-an-integer")
        self.redis.pexpire(self.account_key, 900000)

        result = self.redis.eval(
            LOGIN_FAILURE_RECORD_SCRIPT,
            1,
            self.account_key,
            "900",
        )

        self.assertEqual(result, [-1, 0])

    def test_v1_and_v2_keys_do_not_collide(self):
        self.redis.hset(
            self.old_key,
            mapping={"timestamp": "1", "weight": "20"},
        )
        self.redis.set(self.account_key, "9007199254740993")
        self.redis.pexpire(self.account_key, 900000)

        result = self.redis.eval(
            LOGIN_ACCOUNT_CHECK_SCRIPT,
            1,
            self.account_key,
            "20",
        )

        self.assertEqual(result[0], 0)
        self.assertGreater(self.redis.pttl(self.account_key), 0)
        self.assertTrue(self.redis.hgetall(self.old_key))
        self.assertEqual(
            self.redis.get(self.account_key),
            "9007199254740993",
        )

    def test_redis_version_6_0_1_and_7_4_pass(self):
        self.assertTrue(redis_supports_required_version("6.0.1"))
        self.assertTrue(redis_supports_required_version("7.4"))
        self.assertFalse(redis_supports_required_version("6.0.0"))
