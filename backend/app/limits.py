"""Atomic shared fixed-window limits. Production fails closed without Redis."""

import hashlib
import math
import threading
import time
from contextlib import contextmanager
from functools import lru_cache

from fastapi import HTTPException
from redis import Redis, RedisError

from app.core.config import get_settings

_TAKE = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('PEXPIRE', KEYS[1], ARGV[1]) end
return {count, redis.call('PTTL', KEYS[1])}
"""
_local_turns: dict[str, threading.Lock] = {}
_local_lock = threading.Lock()
_local_sockets: dict[str, tuple[str, float]] = {}


def acquire_socket(session_id: str, token: str, *, ttl_seconds: int = 930) -> bool:
    settings = get_settings()
    if settings.redis_url:
        try:
            return bool(
                redis_client(settings.redis_url).set(
                    f"oneone:socket:{session_id}",
                    token,
                    nx=True,
                    ex=ttl_seconds,
                )
            )
        except RedisError:
            return False
    if settings.is_production:
        return False
    with _local_lock:
        existing = _local_sockets.get(session_id)
        if existing and existing[1] > time.monotonic():
            return False
        _local_sockets[session_id] = (token, time.monotonic() + ttl_seconds)
        return True


def release_socket(session_id: str, token: str) -> None:
    settings = get_settings()
    if settings.redis_url:
        try:
            redis_client(settings.redis_url).eval(
                "if redis.call('GET', KEYS[1]) == ARGV[1] then "
                "return redis.call('DEL', KEYS[1]) else return 0 end",
                1,
                f"oneone:socket:{session_id}",
                token,
            )
        except RedisError:
            pass  # The bounded lease expires even during a Redis outage.
    else:
        with _local_lock:
            if _local_sockets.get(session_id, (None,))[0] == token:
                _local_sockets.pop(session_id, None)


@contextmanager
def runtime_turn_lock(session_id: str):
    settings = get_settings()
    if settings.redis_url:
        lock = redis_client(settings.redis_url).lock(
            f"oneone:turn:{session_id}",
            timeout=150,
            blocking_timeout=0,
        )
    elif settings.is_production:
        raise HTTPException(503, "Shared runtime locks are not configured")
    else:
        with _local_lock:
            lock = _local_turns.setdefault(session_id, threading.Lock())
    acquired = lock.acquire(blocking=False)
    if not acquired:
        raise HTTPException(409, "A turn is already running for this session")
    try:
        yield
    finally:
        lock.release()


@lru_cache
def redis_client(url: str):
    return Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)


def limit_key(key: str) -> str:
    return "oneone:limit:" + hashlib.sha256(key.encode()).hexdigest()


def shared_limit(key: str, limit: int, seconds: float) -> bool:
    settings = get_settings()
    if not settings.redis_url:
        if settings.is_production:
            raise HTTPException(503, "Shared rate limiter is not configured")
        return False
    try:
        count, ttl = redis_client(settings.redis_url).eval(
            _TAKE,
            1,
            limit_key(key),
            math.ceil(seconds * 1000),
        )
    except RedisError as exc:
        raise HTTPException(503, "Shared rate limiter is unavailable") from exc
    if count > limit:
        raise HTTPException(
            429,
            "Too many attempts. Try again later.",
            headers={"Retry-After": str(max(1, math.ceil(ttl / 1000)))},
        )
    return True


def reset_limit(key: str) -> None:
    settings = get_settings()
    if settings.redis_url:
        try:
            redis_client(settings.redis_url).delete(limit_key(key))
        except RedisError as exc:
            raise HTTPException(503, "Shared rate limiter is unavailable") from exc
