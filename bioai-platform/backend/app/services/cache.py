"""Cache layer: Redis-compatible when configured, in-process TTL otherwise.

Provider selection (first match wins, resolved lazily and re-checkable):

1. Upstash Redis REST — ``UPSTASH_REDIS_REST_URL`` + ``UPSTASH_REDIS_REST_TOKEN``
   (free tier exists; REST works from hosts where raw TCP Redis does not,
   e.g. the Hugging Face Space). No account is created by this code: if the
   variables are absent, this provider is simply not used.
2. Redis via ``REDIS_URL`` — only when the variable is explicitly set in the
   environment (the historical ``redis://localhost:6379`` default made every
   hosted boot attempt a doomed ping and then disable caching entirely).
3. In-process TTL cache — bounded by entry count and total bytes, thread
   safe, per-process. This is the honest free default on the single-instance
   HF Space: repeat GEO/UniProt/BLAST lookups are served from memory, and a
   restart simply starts cold. It is NOT shared between instances and is
   never presented as Redis.

Every operation fails open: a cache error is a miss / no-op, never an
exception in the caller's request path. ``cache_provider()`` names the
provider actually in use so health/stats responses label it truthfully.
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

# In-process bounds: enough for GEO series metadata + tool results on a
# free-tier instance without letting cached payloads crowd out analysis RAM.
_MAX_ENTRIES = 512
_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_MAX_VALUE_BYTES = 4 * 1024 * 1024

_lock = threading.Lock()
_memory: dict[str, tuple[float, str]] = {}  # key -> (expires_at_monotonic, value)
_memory_bytes = 0
_stats = {"hits": 0, "misses": 0, "errors": 0, "evictions": 0}

_redis = None
_redis_checked = False


def _upstash_config() -> tuple[str, str] | None:
    url = os.environ.get("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "").strip()
    if url and token:
        return url, token
    return None


def _redis_client():
    """Connect to REDIS_URL once, only if explicitly configured."""
    global _redis, _redis_checked
    if _redis_checked:
        return _redis
    _redis_checked = True
    url = os.environ.get("REDIS_URL", "").strip()
    if not url:
        return None
    try:
        import redis  # local import: optional dependency at runtime

        client = redis.from_url(url, decode_responses=True,
                                socket_connect_timeout=2, socket_timeout=2)
        client.ping()
        _redis = client
        logger.info("Redis cache connected via REDIS_URL")
    except Exception:
        _redis = None
        logger.warning("REDIS_URL set but Redis unreachable — in-process TTL cache in use")
    return _redis


def cache_provider() -> str:
    """Name of the provider actually serving cache reads/writes."""
    if _upstash_config():
        return "upstash-redis-rest"
    if _redis_client() is not None:
        return "redis"
    return "in-process-ttl"


def init_redis() -> None:
    """Startup hook (kept for main.py): resolve and log the real provider."""
    provider = cache_provider()
    logger.info("Cache provider: %s", provider)


def get_redis():
    """Back-compat: the raw Redis client, or None for other providers."""
    return _redis_client()


# ---------------------------------------------------------------------------
# In-process TTL store
# ---------------------------------------------------------------------------

def _memory_get(key: str) -> str | None:
    global _memory_bytes
    now = time.monotonic()
    with _lock:
        item = _memory.get(key)
        if item is None:
            return None
        if item[0] <= now:
            _memory_bytes -= len(item[1].encode("utf-8", "ignore"))
            del _memory[key]
            return None
        return item[1]


def _memory_set(key: str, value: str, ttl: int) -> None:
    global _memory_bytes
    size = len(value.encode("utf-8", "ignore"))
    if size > _MAX_VALUE_BYTES:
        return  # too large to cache in-process; caller still has the value
    with _lock:
        old = _memory.pop(key, None)
        if old is not None:
            _memory_bytes -= len(old[1].encode("utf-8", "ignore"))
        # Evict soonest-to-expire entries until within bounds.
        while _memory and (len(_memory) >= _MAX_ENTRIES
                           or _memory_bytes + size > _MAX_TOTAL_BYTES):
            victim = min(_memory, key=lambda k: _memory[k][0])
            _memory_bytes -= len(_memory[victim][1].encode("utf-8", "ignore"))
            del _memory[victim]
            _stats["evictions"] += 1
        _memory[key] = (time.monotonic() + max(1, ttl), value)
        _memory_bytes += size


def _memory_delete(key: str) -> None:
    global _memory_bytes
    with _lock:
        old = _memory.pop(key, None)
        if old is not None:
            _memory_bytes -= len(old[1].encode("utf-8", "ignore"))


# ---------------------------------------------------------------------------
# Upstash REST (Redis commands over HTTPS)
# ---------------------------------------------------------------------------

def _upstash_command(config: tuple[str, str], command: list) -> Any:
    import httpx

    url, token = config
    response = httpx.post(
        url, json=command,
        headers={"Authorization": f"Bearer {token}"},
        timeout=2.0,
    )
    response.raise_for_status()
    return response.json().get("result")


# ---------------------------------------------------------------------------
# Public API (fail-open)
# ---------------------------------------------------------------------------

def cache_get(key: str) -> str | None:
    try:
        config = _upstash_config()
        if config:
            value = _upstash_command(config, ["GET", key])
        elif _redis_client() is not None:
            value = _redis.get(key)
        else:
            value = _memory_get(key)
    except Exception:
        _stats["errors"] += 1
        logger.warning("Cache read failed for %s — treating as miss", key)
        return None
    if value is not None:
        _stats["hits"] += 1
        return value
    _stats["misses"] += 1
    return None


def cache_set(key: str, value: str, ttl: int = 86400) -> None:
    try:
        config = _upstash_config()
        if config:
            _upstash_command(config, ["SET", key, value, "EX", int(ttl)])
        elif _redis_client() is not None:
            _redis.setex(key, int(ttl), value)
        else:
            _memory_set(key, value, int(ttl))
    except Exception:
        _stats["errors"] += 1
        logger.warning("Cache write failed for %s — continuing uncached", key)


def cache_delete(key: str) -> None:
    try:
        config = _upstash_config()
        if config:
            _upstash_command(config, ["DEL", key])
        elif _redis_client() is not None:
            _redis.delete(key)
        else:
            _memory_delete(key)
    except Exception:
        _stats["errors"] += 1


def cache_get_json(key: str) -> Any | None:
    raw = cache_get(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        cache_delete(key)
        return None


def cache_set_json(key: str, value: Any, ttl: int = 86400) -> bool:
    """Cache a JSON-serialisable value; returns False if it cannot be cached."""
    try:
        raw = json.dumps(value)
    except (TypeError, ValueError):
        return False
    cache_set(key, raw, ttl=ttl)
    return True


def get_cache_stats() -> dict:
    with _lock:
        entries = len(_memory)
        memory_bytes = _memory_bytes
    provider = cache_provider()
    return {
        **_stats,
        "provider": provider,
        # Back-compat field for existing consumers of /api/admin/cache-stats.
        "redis_connected": provider in {"redis", "upstash-redis-rest"},
        "in_process_entries": entries,
        "in_process_bytes": memory_bytes,
    }


def reset_cache_stats() -> None:
    for key in _stats:
        _stats[key] = 0


def clear_cache() -> None:
    """Drop in-process entries (tests / admin). Remote providers untouched."""
    global _memory_bytes
    with _lock:
        _memory.clear()
        _memory_bytes = 0


def ttl_cache(ttl: int = 86400, prefix: str = "cache"):
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        async def wrapper(self, input: dict, *args, **kwargs):
            raw = json.dumps(input, sort_keys=True)
            key_hash = hashlib.sha256(raw.encode()).hexdigest()[:16]
            cache_key = f"{prefix}:{key_hash}"

            cached = cache_get(cache_key)
            if cached is not None:
                try:
                    result = json.loads(cached)
                    if isinstance(result, dict):
                        result["from_cache"] = True
                        result["cache_provider"] = cache_provider()
                    return result
                except (json.JSONDecodeError, TypeError):
                    pass

            result = await func(self, input, *args, **kwargs)
            try:
                cache_set(cache_key, json.dumps(result), ttl=ttl)
            except (TypeError, ValueError):
                pass
            if isinstance(result, dict):
                result["from_cache"] = False
                result["cache_provider"] = cache_provider()
            return result

        return wrapper

    return decorator
