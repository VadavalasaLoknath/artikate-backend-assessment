"""
Redis-backed sliding-window rate limiter.

Chosen approach: sliding window log using a Redis sorted set (ZSET) per
key, where the score is the timestamp (ms) of each request. See
DESIGN.md for the full trade-off discussion against token bucket and
fixed window.

Atomicity: the check-and-increment must be a single atomic operation or
two concurrent workers can both read "199/200" and both proceed, blowing
the limit. We use a Lua script executed via EVAL, which Redis guarantees
to run atomically (single-threaded execution, no other command can run
interleaved with it) — this is stronger than a client-side MULTI/EXEC
pipeline, which can't do conditional logic (read-then-decide) atomically.
"""
import time
import redis
from django.conf import settings

_redis_client = None


def get_redis_client():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis.from_url(settings.REDIS_URL)
    return _redis_client


# KEYS[1] = rate limit key
# ARGV[1] = current timestamp in milliseconds
# ARGV[2] = window size in milliseconds
# ARGV[3] = max requests allowed in the window
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])

-- drop entries older than the window
redis.call('ZREMRANGEBYSCORE', key, 0, now - window_ms)

local current = redis.call('ZCARD', key)

if current < limit then
    -- member must be unique per request; use now + a random-ish suffix
    -- to avoid collisions when two calls land in the same millisecond
    redis.call('ZADD', key, now, now .. '-' .. redis.call('INCR', key .. ':seq'))
    redis.call('PEXPIRE', key, window_ms)
    redis.call('PEXPIRE', key .. ':seq', window_ms)
    return 1
else
    return 0
end
"""


class RateLimitExceeded(Exception):
    pass


class SlidingWindowRateLimiter:
    def __init__(self, key: str, limit: int, window_seconds: int = 60, fail_open: bool = False):
        self.key = f"ratelimit:{key}"
        self.limit = limit
        self.window_ms = window_seconds * 1000
        self.fail_open = fail_open
        self._client = get_redis_client()
        self._script = self._client.register_script(_SLIDING_WINDOW_LUA)

    def allow(self) -> bool:
        """
        Returns True if the caller may proceed, False if the limit is hit.

        Redis failure behaviour: if fail_open=True, a Redis connection error
        is treated as "allow" (never blocks sending email just because Redis
        is briefly down — appropriate for a non-critical throttle). If
        fail_open=False (default), a Redis error raises, and the caller
        (our Celery task) should retry rather than silently bypass the
        limit — appropriate here, since exceeding the provider's 200/min
        cap can get the account suspended, which is worse than a delayed
        email.
        """
        try:
            result = self._script(keys=[self.key], args=[int(time.time() * 1000), self.window_ms, self.limit])
            return bool(result)
        except redis.RedisError:
            if self.fail_open:
                return True
            raise


def email_rate_limiter() -> SlidingWindowRateLimiter:
    return SlidingWindowRateLimiter(
        key="email-provider",
        limit=settings.EMAIL_RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
        fail_open=False,
    )
