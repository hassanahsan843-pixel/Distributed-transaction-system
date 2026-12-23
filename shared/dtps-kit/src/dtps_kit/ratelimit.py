"""Token buckets in Redis, with a stricter local bucket when Redis is down (Blueprint 7.4)."""

import logging
import math
import time
from collections import OrderedDict

from redis.asyncio import Redis
from redis.exceptions import RedisError

from dtps_kit.errors import ApiError

log = logging.getLogger(__name__)
_SCRIPT = """
local now = redis.call('TIME')
local t = now[1] + now[2] / 1000000
local size, rate = tonumber(ARGV[1]), tonumber(ARGV[2])
local saved = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = math.min(size, (tonumber(saved[1]) or size) + (t - (tonumber(saved[2]) or t)) * rate)
local wait = 0
if tokens >= 1 then tokens = tokens - 1 else wait = (1 - tokens) / rate end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'at', tostring(t))
redis.call('PEXPIRE', KEYS[1], math.ceil(size / rate * 1000) + 1000)
return tostring(wait)
"""


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._script = redis.register_script(_SCRIPT)
        self._local: OrderedDict[str, tuple[float, float]] = OrderedDict()

    async def check(self, name: str, subject: str, count: int, seconds: int) -> None:
        """Take one token, or raise 429."""
        key, rate = f"rate:{name}:{subject}", count / seconds
        try:
            wait = float(await self._script(keys=[key], args=[count, rate]))
        except RedisError, OSError:
            log.warning("rate limits use local memory")
            wait = self._check_locally(key, max(1, count // 2), rate / 2)
        if wait > 0:
            raise ApiError(429, "RATE_LIMITED", "Too many requests", retry_after=math.ceil(wait))

    def _check_locally(self, key: str, size: int, rate: float) -> float:
        now = time.monotonic()
        tokens, at = self._local.pop(key, (float(size), now))
        tokens = min(size, tokens + (now - at) * rate)
        wait = 0.0 if tokens >= 1 else (1 - tokens) / rate
        self._local[key] = (tokens - 1 if tokens >= 1 else tokens, now)
        if len(self._local) > 10_000:
            self._local.popitem(last=False)
        return wait
