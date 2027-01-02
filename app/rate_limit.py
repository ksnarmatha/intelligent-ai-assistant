import hashlib
import hmac
import ipaddress
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import NoReturn, Protocol

from fastapi import Depends, HTTPException, Request

from app.models import User
from app.security import get_current_active_user

logger = logging.getLogger(__name__)

UPSTASH_UNAVAILABLE_MESSAGE = "Rate limiting is temporarily unavailable."


@dataclass(frozen=True)
class RateLimitPolicy:
    max_requests: int
    window_seconds: int
    prefix: str


REGISTRATION_IP_POLICY = RateLimitPolicy(
    max_requests=5,
    window_seconds=60 * 60,
    prefix="intelligent-ai-assistant:rate-limit:register-ip:v1",
)
LOGIN_IP_POLICY = RateLimitPolicy(
    max_requests=20,
    window_seconds=15 * 60,
    prefix="intelligent-ai-assistant:rate-limit:login-ip:v1",
)
LOGIN_ACCOUNT_POLICY = RateLimitPolicy(
    max_requests=20,
    window_seconds=15 * 60,
    prefix="intelligent-ai-assistant:rate-limit:login-account:v1",
)
LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX = (
    "intelligent-ai-assistant:rate-limit:login-account-failure-counter:v2"
)
ASK_MINUTE_POLICY = RateLimitPolicy(
    max_requests=10,
    window_seconds=60,
    prefix="intelligent-ai-assistant:rate-limit:ask-user-minute:v1",
)
ASK_DAILY_POLICY = RateLimitPolicy(
    max_requests=100,
    window_seconds=24 * 60 * 60,
    prefix="intelligent-ai-assistant:rate-limit:ask-user-day:v1",
)
CONVERSATION_POLICY = RateLimitPolicy(
    max_requests=60,
    window_seconds=60,
    prefix="intelligent-ai-assistant:rate-limit:conversation-user-minute:v1",
)

MAX_SIGNED_INT64 = 9223372036854775807
MAX_FAILURE_TTL_MS = 900000


LOGIN_ACCOUNT_CHECK_SCRIPT = r"""
local function normalize_decimal(value)
    if type(value) ~= "string"
       or not string.match(value, '^%d+$')
    then
        return nil
    end

    local normalized = string.gsub(value, '^0+', '')
    if normalized == '' then
        normalized = '0'
    end

    if #normalized > 19 then
        return nil
    end

    if #normalized == 19
       and normalized > '9223372036854775807'
    then
        return nil
    end

    return normalized
end

local function decimal_compare(left, right)
    if #left ~= #right then
        if #left < #right then
            return -1
        end
        return 1
    end

    if left == right then
        return 0
    end
    if left < right then
        return -1
    end
    return 1
end

if redis.call('EXISTS', KEYS[1]) == 0 then
    return {1, 0}
end

local ttl_ms = redis.call('PTTL', KEYS[1])
if ttl_ms <= 0 or ttl_ms > 900000 then
    return {-1, 0}
end

local raw_count = redis.call('GET', KEYS[1])
if not raw_count then
    return {-1, 0}
end

local count = normalize_decimal(raw_count)
if not count then
    return {-1, 0}
end

local maximum = normalize_decimal(ARGV[1])
if not maximum then
    return {-1, 0}
end

if decimal_compare(count, maximum) < 0 then
    return {1, 0}
end

return {0, math.max(1, math.ceil(ttl_ms / 1000))}
"""


LOGIN_FAILURE_RECORD_SCRIPT = r"""
local function normalize_decimal(value)
    if type(value) ~= "string"
       or not string.match(value, '^%d+$')
    then
        return nil
    end

    local normalized = string.gsub(value, '^0+', '')
    if normalized == '' then
        normalized = '0'
    end

    if #normalized > 19 then
        return nil
    end

    if #normalized == 19
       and normalized > '9223372036854775807'
    then
        return nil
    end

    return normalized
end

local existed = redis.call('EXISTS', KEYS[1])

if existed == 1 then
    local ttl_ms = redis.call('PTTL', KEYS[1])
    if ttl_ms <= 0 or ttl_ms > 900000 then
        return {-1, 0}
    end

    local raw_count = redis.call('GET', KEYS[1])
    if not raw_count then
        return {-1, 0}
    end

    if not normalize_decimal(raw_count) then
        return {-1, 0}
    end
end

local increment_result = redis.pcall('INCR', KEYS[1])
if type(increment_result) == 'table'
   and increment_result.err
then
    return {-1, 0}
end

if type(increment_result) ~= 'number' then
    return {-1, 0}
end

if existed == 0 then
    local ttl_seconds = tonumber(ARGV[1])
    if not ttl_seconds
       or ttl_seconds ~= 900
    then
        redis.call('DEL', KEYS[1])
        return {-1, 0}
    end

    if redis.call('EXPIRE', KEYS[1], ttl_seconds) ~= 1 then
        redis.call('DEL', KEYS[1])
        return {-1, 0}
    end
end

local raw_count = redis.call('GET', KEYS[1])
if not raw_count then
    return {-1, 0}
end

local exact_count = normalize_decimal(raw_count)
if not exact_count then
    return {-1, 0}
end

local ttl_ms = redis.call('PTTL', KEYS[1])
if ttl_ms <= 0 or ttl_ms > 900000 then
    return {-1, 0}
end

return {exact_count, ttl_ms}
"""

LOGIN_FAILURE_RESET_SCRIPT = r"""
return redis.call('DEL', KEYS[1])
"""


class LimitResponse(Protocol):
    allowed: bool
    reset: float


class Limiter(Protocol):
    def limit(self, identifier: str) -> LimitResponse: ...


def _exact_int(value: object) -> bool:
    return type(value) is int


def _generic_503() -> NoReturn:
    raise HTTPException(
        status_code=503,
        detail=UPSTASH_UNAVAILABLE_MESSAGE,
    ) from None


def _parse_account_check_result(result: object):
    if type(result) not in (list, tuple):
        _generic_503()
    if len(result) != 2:
        _generic_503()

    decision = result[0]
    ttl_value = result[1]

    if not _exact_int(decision) or not _exact_int(ttl_value):
        _generic_503()

    if decision == -1:
        _generic_503()

    if decision == 1:
        if ttl_value != 0:
            _generic_503()
        return "allow"

    if decision == 0:
        if ttl_value < 1 or ttl_value > 900:
            _generic_503()
        return "deny", ttl_value

    _generic_503()


def _parse_failure_record_result(result: object):
    if type(result) not in (list, tuple):
        _generic_503()
    if len(result) != 2:
        _generic_503()

    count_text = result[0]
    ttl_ms = result[1]

    if type(count_text) is not str:
        _generic_503()
    if not count_text:
        _generic_503()
    if not count_text.isascii() or not count_text.isdecimal():
        _generic_503()
    if len(count_text) > 1 and count_text.startswith("0"):
        _generic_503()
    if len(count_text) > 19:
        _generic_503()
    if len(count_text) == 19 and count_text > "9223372036854775807":
        _generic_503()
    if not _exact_int(ttl_ms):
        _generic_503()
    if ttl_ms < 1 or ttl_ms > MAX_FAILURE_TTL_MS:
        _generic_503()

    count = int(count_text)
    if count < 1 or count > MAX_SIGNED_INT64:
        _generic_503()

    return count, ttl_ms


def redis_supports_required_version(value: str) -> bool:
    match = re.fullmatch(
        r"\s*(\d+)\.(\d+)(?:\.(\d+))?\s*",
        str(value),
    )
    if not match:
        return False

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3) or 0)
    return (major, minor, patch) >= (6, 0, 1)


class RateLimitService:
    def __init__(
        self,
        *,
        registration_ip_limiter: Limiter,
        login_ip_limiter: Limiter,
        ask_minute_limiter: Limiter,
        ask_daily_limiter: Limiter,
        conversation_limiter: Limiter,
        email_hmac_key: str,
        redis_client: object | None,
    ) -> None:
        self._registration_ip_limiter = registration_ip_limiter
        self._login_ip_limiter = login_ip_limiter
        self._ask_minute_limiter = ask_minute_limiter
        self._ask_daily_limiter = ask_daily_limiter
        self._conversation_limiter = conversation_limiter
        self._email_hmac_key = email_hmac_key.encode("utf-8")
        self._redis_client = redis_client

    def check_registration(self, request: Request) -> None:
        client_ip = get_client_ip(request)
        self._check_limits(((self._registration_ip_limiter, client_ip),))

    def check_login(self, request: Request, email: str) -> None:
        client_ip = get_client_ip(request)
        self._check_limits(((self._login_ip_limiter, client_ip),))

        if self._redis_client is None:
            _generic_503()

        account_key = (
            f"{LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX}:{self.account_identifier(email)}"
        )

        try:
            result = self._redis_client.eval(
                LOGIN_ACCOUNT_CHECK_SCRIPT,
                [account_key],
                [str(LOGIN_ACCOUNT_POLICY.max_requests)],
            )
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Login account-limit check failed (%s)",
                type(error).__name__,
            )
            _generic_503()

        parsed = _parse_account_check_result(result)
        if parsed[0] == "deny":
            raise HTTPException(
                status_code=429,
                detail="Too many requests. Please try again later.",
                headers={"Retry-After": str(parsed[1])},
            )

    def record_login_failure(
        self,
        http_request: Request,
        email: str,
    ) -> None:
        _ = http_request

        if self._redis_client is None:
            _generic_503()

        account_key = (
            f"{LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX}:{self.account_identifier(email)}"
        )

        try:
            result = self._redis_client.eval(
                LOGIN_FAILURE_RECORD_SCRIPT,
                [account_key],
                [str(LOGIN_ACCOUNT_POLICY.window_seconds)],
            )
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Login failure recording failed (%s)",
                type(error).__name__,
            )
            _generic_503()

        _parse_failure_record_result(result)

    def reset_login_failures(self, email: str) -> None:
        if self._redis_client is None:
            _generic_503()

        account_key = (
            f"{LOGIN_ACCOUNT_FAILURE_COUNTER_PREFIX}:{self.account_identifier(email)}"
        )

        try:
            result = self._redis_client.eval(
                LOGIN_FAILURE_RESET_SCRIPT,
                [account_key],
                [],
            )
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Login failure counter reset failed (%s)",
                type(error).__name__,
            )
            _generic_503()

        if type(result) is not int or result not in (0, 1):
            _generic_503()

    def check_ask(self, user_id: int) -> None:
        identifier = str(user_id)
        self._check_limits(
            (
                (self._ask_minute_limiter, identifier),
                (self._ask_daily_limiter, identifier),
            )
        )

    def check_conversation(self, user_id: int) -> None:
        self._check_limits(((self._conversation_limiter, str(user_id)),))

    def account_identifier(self, email: str) -> str:
        normalized_email = email.strip().lower()
        message = b"login-account:v1:" + normalized_email.encode("utf-8")
        digest = hmac.new(self._email_hmac_key, message, hashlib.sha256).hexdigest()
        return f"email-hmac:{digest}"

    @staticmethod
    def _check_limits(
        limits: tuple[tuple[Limiter, str], ...],
    ) -> None:
        try:
            for limiter, identifier in limits:
                response = limiter.limit(identifier)
                if response.allowed:
                    continue

                reset = float(response.reset)
                if not math.isfinite(reset):
                    raise ValueError("Invalid rate-limit reset timestamp")
                # Move past the boundary so the previous window's weight can decay.
                retry_after = max(1, math.ceil(reset - time.time()) + 1)
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests. Please try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
        except HTTPException:
            raise
        except Exception as error:  # noqa: BLE001
            logger.error("Upstash rate-limit check failed (%s)", type(error).__name__)
            raise HTTPException(
                status_code=503,
                detail=UPSTASH_UNAVAILABLE_MESSAGE,
            ) from None


def get_client_ip(request: Request) -> str:
    if os.getenv("VERCEL") == "1":
        raw_ip = request.headers.get("x-forwarded-for")
        if not raw_ip or "," in raw_ip:
            raise HTTPException(
                status_code=503,
                detail=UPSTASH_UNAVAILABLE_MESSAGE,
            )
        raw_ip = raw_ip.strip()
    else:
        client = request.client
        raw_ip = client.host if client is not None else ""

    try:
        return str(ipaddress.ip_address(raw_ip))
    except ValueError:
        raise HTTPException(
            status_code=503,
            detail=UPSTASH_UNAVAILABLE_MESSAGE,
        ) from None


_rate_limit_service: RateLimitService | None = None
_service_lock = threading.Lock()


def initialize_rate_limit_service() -> RateLimitService:
    global _rate_limit_service

    if _rate_limit_service is not None:
        return _rate_limit_service

    with _service_lock:
        if _rate_limit_service is not None:
            return _rate_limit_service

        try:
            redis_url = os.getenv("UPSTASH_REDIS_REST_URL")
            redis_token = os.getenv("UPSTASH_REDIS_REST_TOKEN")
            rate_limit_email_hmac_secret = os.getenv("RATE_LIMIT_EMAIL_HMAC_SECRET")
            if not redis_url or not redis_token:
                raise RuntimeError("Required Upstash configuration is missing.")

            if (
                not rate_limit_email_hmac_secret
                or len(rate_limit_email_hmac_secret.encode("utf-8")) < 32
            ):
                raise RuntimeError(
                    "Rate-limit email HMAC secret is missing or too short."
                )

            from upstash_ratelimit import Ratelimit, SlidingWindow
            from upstash_redis import Redis

            redis = Redis(
                url=redis_url,
                token=redis_token,
                allow_telemetry=False,
            )

            def create_limiter(policy: RateLimitPolicy) -> Limiter:
                return Ratelimit(
                    redis=redis,
                    limiter=SlidingWindow(
                        max_requests=policy.max_requests,
                        window=policy.window_seconds,
                        unit="s",
                    ),
                    prefix=policy.prefix,
                )

            _rate_limit_service = RateLimitService(
                registration_ip_limiter=create_limiter(REGISTRATION_IP_POLICY),
                login_ip_limiter=create_limiter(LOGIN_IP_POLICY),
                ask_minute_limiter=create_limiter(ASK_MINUTE_POLICY),
                ask_daily_limiter=create_limiter(ASK_DAILY_POLICY),
                conversation_limiter=create_limiter(CONVERSATION_POLICY),
                email_hmac_key=rate_limit_email_hmac_secret,
                redis_client=redis,
            )
            return _rate_limit_service
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Upstash rate-limiter initialization failed (%s)",
                type(error).__name__,
            )
            raise RuntimeError(
                "Upstash rate limiting could not be initialized."
            ) from None


def get_rate_limit_service() -> RateLimitService:
    try:
        return initialize_rate_limit_service()
    except RuntimeError:
        raise HTTPException(
            status_code=503,
            detail=UPSTASH_UNAVAILABLE_MESSAGE,
        ) from None


def get_rate_limited_current_user(
    current_user: User = Depends(get_current_active_user),  # noqa: B008
    rate_limits: RateLimitService = Depends(get_rate_limit_service),  # noqa: B008
) -> User:
    rate_limits.check_ask(current_user.id)
    return current_user


def get_rate_limited_conversation_user(
    current_user: User = Depends(get_current_active_user),  # noqa: B008
    rate_limits: RateLimitService = Depends(get_rate_limit_service),  # noqa: B008
) -> User:
    rate_limits.check_conversation(current_user.id)
    return current_user
