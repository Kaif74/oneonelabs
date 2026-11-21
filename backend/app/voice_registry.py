"""Atomic voice-worker registration, capacity admission and ownership leases.

Redis is the shared source of truth when configured. A process-local fallback is
used by development and tests; it is intentionally not a multi-process
coordination mechanism.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from redis import RedisError

from app.core.config import get_settings
from app.limits import redis_client

WORKERS_KEY = "oneone:voice:workers"
INSTALLATION_SESSIONS_KEY = "oneone:voice:installation:sessions"
INSTALLATION_RESERVATIONS_KEY = "oneone:voice:installation:reservations"
GENERATION_KEY = "oneone:voice:generation"
PROOF_PREFIX = "oneone:voice:proof:"
RESERVATION_PREFIX = "oneone:voice:reservation:"

_ADMIT = """
local session_key = KEYS[1]
local workspace_key = KEYS[2]
local installation_key = KEYS[3]
local generation_key = KEYS[4]
local reservation_key = KEYS[5]
local workspace_reservations_key = KEYS[6]
local installation_reservations_key = KEYS[7]
local now = tonumber(ARGV[1])
local lease = tonumber(ARGV[2])
local workspace_limit = tonumber(ARGV[3])
local installation_limit = tonumber(ARGV[4])
local stale = tonumber(ARGV[5])
local session_id = ARGV[6]
local workspace_id = ARGV[7]
local worker_count = tonumber(ARGV[8])
local floor = tonumber(ARGV[9 + worker_count] or '0')
if redis.call('EXISTS', session_key) == 1 then
  return {0, 'already_owned', 0, ''}
end
local reserved = redis.call('EXISTS', reservation_key)
if reserved == 1 then
  local reserved_workspace = redis.call('HGET', reservation_key, 'workspace_id') or ''
  if reserved_workspace ~= workspace_id then
    return {0, 'reservation_conflict', 0, ''}
  end
else
  redis.call('ZREMRANGEBYSCORE', workspace_key, '-inf', now)
  redis.call('ZREMRANGEBYSCORE', workspace_reservations_key, '-inf', now)
  if redis.call('ZCARD', workspace_key)
      + redis.call('ZCARD', workspace_reservations_key) >= workspace_limit then
    return {0, 'workspace_capacity', 0, ''}
  end
  redis.call('ZREMRANGEBYSCORE', installation_key, '-inf', now)
  redis.call('ZREMRANGEBYSCORE', installation_reservations_key, '-inf', now)
  if redis.call('ZCARD', installation_key)
      + redis.call('ZCARD', installation_reservations_key) >= installation_limit then
    return {0, 'installation_capacity', 0, ''}
  end
end
if reserved == 0 then
  local pool_stale = stale
  local pool_capacity = 0
  for _, worker_id in ipairs(redis.call('SMEMBERS', 'oneone:voice:workers')) do
    local worker = redis.call('HMGET', 'oneone:voice:worker:' .. worker_id,
      'capacity', 'last_seen', 'draining')
    if tonumber(worker[2] or '0') >= now - pool_stale and worker[3] ~= '1' then
      pool_capacity = pool_capacity + tonumber(worker[1] or '0')
    end
  end
  local allocated = redis.call('ZCARD', installation_key)
    + redis.call('ZCARD', installation_reservations_key)
  if allocated >= pool_capacity then
    return {0, 'worker_capacity', 0, ''}
  end
end
local best_id = ''
local best_count = -1
local best_url = ''
for i = 1, worker_count do
  local worker_id = ARGV[8 + i]
  local worker_key = 'oneone:voice:worker:' .. worker_id
  local data = redis.call('HMGET', worker_key, 'url', 'capacity', 'last_seen', 'draining')
  local url = data[1]
  local capacity = tonumber(data[2] or '0')
  local seen = tonumber(data[3] or '0')
  local draining = data[4]
  if url and capacity and capacity > 0 and seen and (now - seen) <= stale and draining ~= '1' then
    local sessions_key = worker_key .. ':sessions'
    redis.call('ZREMRANGEBYSCORE', sessions_key, '-inf', now)
    local count = redis.call('ZCARD', sessions_key)
    if count < capacity and (best_count < 0 or count < best_count) then
      best_count = count
      best_id = worker_id
      best_url = url
    end
  end
end
if best_id == '' then
  return {0, 'worker_capacity', 0, ''}
end
if tonumber(redis.call('GET', generation_key) or '0') < floor then
  redis.call('SET', generation_key, floor)
end
local generation = redis.call('INCR', generation_key)
local lease_until = now + lease
if reserved == 1 then
  redis.call('ZREM', workspace_reservations_key, session_id)
  redis.call('ZREM', installation_reservations_key, session_id)
  redis.call('DEL', reservation_key)
end
redis.call('ZADD', 'oneone:voice:worker:' .. best_id .. ':sessions', lease_until, session_id)
redis.call('ZADD', workspace_key, lease_until, session_id)
redis.call('ZADD', installation_key, lease_until, session_id)
local membership_ttl = lease * 2
redis.call('PEXPIRE', 'oneone:voice:worker:' .. best_id .. ':sessions', membership_ttl)
redis.call('PEXPIRE', workspace_key, membership_ttl)
redis.call('PEXPIRE', installation_key, membership_ttl)
redis.call(
  'HSET', session_key,
  'worker_id', best_id,
  'workspace_id', workspace_id,
  'generation', generation,
  'lease_until', lease_until
)
redis.call('PEXPIRE', session_key, lease)
return {1, best_id, generation, best_url}
"""

_RESERVE = """
local session_key = KEYS[1]
local reservation_key = KEYS[2]
local workspace_reservations_key = KEYS[3]
local installation_reservations_key = KEYS[4]
local workspace_key = KEYS[5]
local installation_key = KEYS[6]
local now = tonumber(ARGV[1])
local lease = tonumber(ARGV[2])
local workspace_limit = tonumber(ARGV[3])
local installation_limit = tonumber(ARGV[4])
local reservation_id = ARGV[5]
local workspace_id = ARGV[6]
if redis.call('EXISTS', session_key) == 1 then
  return {1, 'already_owned'}
end
if redis.call('EXISTS', reservation_key) == 1 then
  local reserved_workspace = redis.call('HGET', reservation_key, 'workspace_id') or ''
  if reserved_workspace ~= workspace_id then
    return {0, 'reservation_conflict'}
  end
  local expires_at = now + lease
  redis.call('HSET', reservation_key, 'expires_at', expires_at)
  redis.call('ZADD', workspace_reservations_key, expires_at, reservation_id)
  redis.call('ZADD', installation_reservations_key, expires_at, reservation_id)
  redis.call('PEXPIRE', reservation_key, lease)
  redis.call('PEXPIRE', workspace_reservations_key, lease * 2)
  redis.call('PEXPIRE', installation_reservations_key, lease * 2)
  return {1, 'reserved'}
end
redis.call('ZREMRANGEBYSCORE', workspace_key, '-inf', now)
redis.call('ZREMRANGEBYSCORE', workspace_reservations_key, '-inf', now)
if redis.call('ZCARD', workspace_key)
    + redis.call('ZCARD', workspace_reservations_key) >= workspace_limit then
  return {0, 'workspace_capacity'}
end
redis.call('ZREMRANGEBYSCORE', installation_key, '-inf', now)
redis.call('ZREMRANGEBYSCORE', installation_reservations_key, '-inf', now)
if redis.call('ZCARD', installation_key)
    + redis.call('ZCARD', installation_reservations_key) >= installation_limit then
  return {0, 'installation_capacity'}
end
if ARGV[7] == '1' then
  local pool_stale = tonumber(ARGV[8])
  local pool_capacity = 0
  for _, worker_id in ipairs(redis.call('SMEMBERS', 'oneone:voice:workers')) do
    local worker = redis.call('HMGET', 'oneone:voice:worker:' .. worker_id,
      'capacity', 'last_seen', 'draining')
    if tonumber(worker[2] or '0') >= now - pool_stale and worker[3] ~= '1' then
      pool_capacity = pool_capacity + tonumber(worker[1] or '0')
    end
  end
  local allocated = redis.call('ZCARD', installation_key)
    + redis.call('ZCARD', installation_reservations_key)
  if allocated >= pool_capacity then
    return {0, 'worker_capacity'}
  end
end
local expires_at = now + lease
redis.call('ZADD', workspace_reservations_key, expires_at, reservation_id)
redis.call('ZADD', installation_reservations_key, expires_at, reservation_id)
redis.call(
  'HSET', reservation_key,
  'workspace_id', workspace_id,
  'expires_at', expires_at
)
redis.call('PEXPIRE', reservation_key, lease)
redis.call('PEXPIRE', workspace_reservations_key, lease * 2)
redis.call('PEXPIRE', installation_reservations_key, lease * 2)
return {1, 'reserved'}
"""

_EXTEND_RESERVATION = """
local reservation_key = KEYS[1]
local workspace_reservations_key = KEYS[2]
local installation_reservations_key = KEYS[3]
local now = tonumber(ARGV[1])
local lease = tonumber(ARGV[2])
local reservation_id = ARGV[3]
if redis.call('EXISTS', reservation_key) == 0 then
  return 0
end
local expires_at = now + lease
redis.call('HSET', reservation_key, 'expires_at', expires_at)
redis.call('ZADD', workspace_reservations_key, expires_at, reservation_id)
redis.call('ZADD', installation_reservations_key, expires_at, reservation_id)
redis.call('PEXPIRE', reservation_key, lease)
redis.call('PEXPIRE', workspace_reservations_key, lease * 2)
redis.call('PEXPIRE', installation_reservations_key, lease * 2)
return 1
"""

_RELEASE_RESERVATION = """
local reservation_key = KEYS[1]
local workspace_reservations_key = KEYS[2]
local installation_reservations_key = KEYS[3]
local reservation_id = ARGV[1]
redis.call('DEL', reservation_key)
redis.call('ZREM', workspace_reservations_key, reservation_id)
redis.call('ZREM', installation_reservations_key, reservation_id)
return 1
"""

_RENEW = """
local session_key = KEYS[1]
local worker_id = ARGV[1]
local generation = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local lease = tonumber(ARGV[4])
local data = redis.call('HMGET', session_key, 'worker_id', 'workspace_id', 'generation')
if data[1] ~= worker_id or tonumber(data[3] or '0') ~= generation then
  return 0
end
local lease_until = now + lease
redis.call('HSET', session_key, 'lease_until', lease_until)
redis.call('PEXPIRE', session_key, lease)
redis.call('ZADD', 'oneone:voice:worker:' .. worker_id .. ':sessions', lease_until, ARGV[5])
redis.call('ZADD', 'oneone:voice:workspace:' .. data[2] .. ':sessions', lease_until, ARGV[5])
redis.call('ZADD', 'oneone:voice:installation:sessions', lease_until, ARGV[5])
redis.call('PEXPIRE', 'oneone:voice:worker:' .. worker_id .. ':sessions', lease * 2)
redis.call('PEXPIRE', 'oneone:voice:workspace:' .. data[2] .. ':sessions', lease * 2)
redis.call('PEXPIRE', 'oneone:voice:installation:sessions', lease * 2)
return 1
"""

_RELEASE = """
local session_key = KEYS[1]
local worker_id = ARGV[1]
local generation = tonumber(ARGV[2])
local session_id = ARGV[3]
local data = redis.call('HMGET', session_key, 'worker_id', 'workspace_id', 'generation')
if data[1] ~= worker_id or tonumber(data[3] or '0') ~= generation then
  return 0
end
redis.call('DEL', session_key)
redis.call('ZREM', 'oneone:voice:worker:' .. worker_id .. ':sessions', session_id)
redis.call('ZREM', 'oneone:voice:workspace:' .. data[2] .. ':sessions', session_id)
redis.call('ZREM', 'oneone:voice:installation:sessions', session_id)
return 1
"""


class VoiceRegistryError(RuntimeError):
    pass


class VoiceRegistryUnavailable(VoiceRegistryError):
    pass


class VoiceAdmissionError(VoiceRegistryError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class WorkerRecord:
    worker_id: str
    url: str
    capacity: int
    active: int
    draining: bool
    last_seen: float


@dataclass(frozen=True)
class VoiceAdmission:
    worker_id: str
    url: str
    generation: int
    lease_until: float


@dataclass
class _LocalWorker:
    url: str
    capacity: int
    draining: bool
    last_seen: float


@dataclass
class _LocalSession:
    worker_id: str
    workspace_id: str
    generation: int
    lease_until: float


@dataclass
class _LocalReservation:
    workspace_id: str
    expires_at: float


_local_lock = threading.RLock()
_local_workers: dict[str, _LocalWorker] = {}
_local_sessions: dict[str, _LocalSession] = {}
_local_reservations: dict[str, _LocalReservation] = {}
_local_proofs: dict[str, float] = {}
_local_generation = 0


def _registry_settings():
    settings = get_settings()
    if settings.is_production and not settings.redis_url:
        raise VoiceRegistryUnavailable("Shared voice registry is not configured")
    return settings


def _now_ms() -> int:
    return int(time.time() * 1000)


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _worker_key(worker_id: str) -> str:
    return f"oneone:voice:worker:{worker_id}"


def _worker_sessions_key(worker_id: str) -> str:
    return f"{_worker_key(worker_id)}:sessions"


def _workspace_sessions_key(workspace_id: str) -> str:
    return f"oneone:voice:workspace:{workspace_id}:sessions"


def _session_key(session_id: str) -> str:
    return f"oneone:voice:session:{session_id}"


def _reservation_key(reservation_id: str) -> str:
    return RESERVATION_PREFIX + reservation_id


def _workspace_reservations_key(workspace_id: str) -> str:
    return f"oneone:voice:workspace:{workspace_id}:reservations"


def reservation_reason(reason: str) -> str:
    """Map a registry reason to an operator-safe capacity message."""

    return {
        "already_owned": "This voice session is already connected",
        "reservation_conflict": "The capacity reservation belongs to another workspace",
        "workspace_capacity": "Voice capacity reached for this workspace",
        "installation_capacity": "Voice capacity reached for this installation",
        "worker_capacity": "No voice worker capacity is available",
    }.get(reason, "Voice capacity is unavailable")


def _redis():
    settings = _registry_settings()
    if not settings.redis_url:
        return None
    return redis_client(settings.redis_url)


def register_worker(
    worker_id: str,
    url: str,
    capacity: int,
    *,
    draining: bool = False,
    ttl_seconds: int = 30,
) -> None:
    if capacity < 1:
        raise VoiceRegistryError("Worker capacity must be positive")
    settings = _registry_settings()
    now = time.time()
    if settings.redis_url:
        try:
            client = redis_client(settings.redis_url)
            key = _worker_key(worker_id)
            client.hset(
                key,
                mapping={
                    "url": url,
                    "capacity": capacity,
                    "last_seen": _now_ms(),
                    "draining": "1" if draining else "0",
                },
            )
            client.expire(key, max(5, ttl_seconds))
            client.sadd(WORKERS_KEY, worker_id)
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice worker registry is unavailable") from exc
        return
    with _local_lock:
        _local_workers[worker_id] = _LocalWorker(
            url=url,
            capacity=capacity,
            draining=draining,
            last_seen=now,
        )


def unregister_worker(worker_id: str) -> None:
    settings = _registry_settings()
    if settings.redis_url:
        try:
            client = redis_client(settings.redis_url)
            client.delete(_worker_key(worker_id))
            client.srem(WORKERS_KEY, worker_id)
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice worker registry is unavailable") from exc
        return
    with _local_lock:
        _local_workers.pop(worker_id, None)
        for session_id, item in list(_local_sessions.items()):
            if item.worker_id == worker_id:
                _local_sessions.pop(session_id, None)


def list_workers(*, stale_after_seconds: float = 20) -> list[WorkerRecord]:
    settings = _registry_settings()
    now = time.time()
    stale = max(1.0, stale_after_seconds)
    if settings.redis_url:
        try:
            client = redis_client(settings.redis_url)
            ids = sorted(client.smembers(WORKERS_KEY))
            records: list[WorkerRecord] = []
            stale_ids: list[str] = []
            for raw_id in ids:
                worker_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
                data = client.hgetall(_worker_key(worker_id))
                if not data:
                    stale_ids.append(worker_id)
                    continue
                decoded = {
                    (key.decode() if isinstance(key, bytes) else key): (
                        value.decode() if isinstance(value, bytes) else value
                    )
                    for key, value in data.items()
                }
                last_seen = float(decoded.get("last_seen", 0)) / 1000
                if now - last_seen > stale:
                    stale_ids.append(worker_id)
                    continue
                sessions_key = _worker_sessions_key(worker_id)
                client.zremrangebyscore(sessions_key, "-inf", _now_ms())
                records.append(
                    WorkerRecord(
                        worker_id=worker_id,
                        url=decoded.get("url", ""),
                        capacity=int(decoded.get("capacity", 0) or 0),
                        active=int(client.zcard(sessions_key)),
                        draining=decoded.get("draining") == "1",
                        last_seen=last_seen,
                    )
                )
            if stale_ids:
                client.srem(WORKERS_KEY, *stale_ids)
            return records
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice worker registry is unavailable") from exc
    with _local_lock:
        _prune_local(now)
        return [
            WorkerRecord(
                worker_id=worker_id,
                url=item.url,
                capacity=item.capacity,
                active=_local_active(worker_id),
                draining=item.draining,
                last_seen=item.last_seen,
            )
            for worker_id, item in _local_workers.items()
            if now - item.last_seen <= stale
        ]


def reserve_voice_capacity(
    reservation_id: str,
    workspace_id: str,
    *,
    workspace_limit: int,
    installation_limit: int,
    lease_seconds: int,
) -> None:
    """Atomically reserve a workspace/installation voice slot before dialing.

    Pending and ringing carrier calls consume a slot even before media connects.
    The reservation is transferred to worker ownership by ``admit_voice_session``
    without counting the same call twice. Reservations expire if media never
    connects so a lost call cannot hold capacity forever.
    """

    if workspace_limit < 1 or installation_limit < 1:
        raise VoiceRegistryError("Voice capacity limits must be positive")
    settings = _registry_settings()
    lease_ms = max(5, lease_seconds) * 1000
    now = _now_ms()
    if settings.redis_url:
        try:
            result = redis_client(settings.redis_url).eval(
                _RESERVE,
                6,
                _session_key(reservation_id),
                _reservation_key(reservation_id),
                _workspace_reservations_key(workspace_id),
                INSTALLATION_RESERVATIONS_KEY,
                _workspace_sessions_key(workspace_id),
                INSTALLATION_SESSIONS_KEY,
                now,
                lease_ms,
                workspace_limit,
                installation_limit,
                reservation_id,
                workspace_id,
                "1" if settings.voice_worker_enabled else "0",
                max(5, settings.voice_worker_heartbeat_seconds * 3) * 1000,
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice capacity service is unavailable") from exc
        if not result or int(result[0]) != 1:
            reason = _text(result[1]) if result and len(result) > 1 else "workspace_capacity"
            raise VoiceAdmissionError(reason)
        return
    with _local_lock:
        _prune_local(now / 1000)
        if reservation_id in _local_sessions:
            return
        existing = _local_reservations.get(reservation_id)
        if existing is not None:
            if existing.workspace_id != workspace_id:
                raise VoiceAdmissionError("reservation_conflict")
            existing.expires_at = now / 1000 + max(5, lease_seconds)
            return
        workspace_count = sum(
            1 for item in _local_sessions.values() if item.workspace_id == workspace_id
        ) + sum(
            1 for item in _local_reservations.values() if item.workspace_id == workspace_id
        )
        if workspace_count >= workspace_limit:
            raise VoiceAdmissionError("workspace_capacity")
        if len(_local_sessions) + len(_local_reservations) >= installation_limit:
            raise VoiceAdmissionError("installation_capacity")
        if settings.voice_worker_enabled:
            pool_capacity = sum(
                worker.capacity
                for worker in _local_workers.values()
                if not worker.draining
                and now / 1000 - worker.last_seen
                <= max(5, settings.voice_worker_heartbeat_seconds * 3)
            )
            if len(_local_sessions) + len(_local_reservations) >= pool_capacity:
                raise VoiceAdmissionError("worker_capacity")
        _local_reservations[reservation_id] = _LocalReservation(
            workspace_id=workspace_id,
            expires_at=now / 1000 + max(5, lease_seconds),
        )


def extend_voice_reservation(
    reservation_id: str, workspace_id: str, *, lease_seconds: int
) -> bool:
    """Extend an ambiguous call's capacity hold after a crash or timeout."""

    settings = _registry_settings()
    lease_ms = max(5, lease_seconds) * 1000
    now = _now_ms()
    if settings.redis_url:
        try:
            return bool(
                redis_client(settings.redis_url).eval(
                    _EXTEND_RESERVATION,
                    3,
                    _reservation_key(reservation_id),
                    _workspace_reservations_key(workspace_id),
                    INSTALLATION_RESERVATIONS_KEY,
                    now,
                    lease_ms,
                    reservation_id,
                )
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice capacity service is unavailable") from exc
    with _local_lock:
        item = _local_reservations.get(reservation_id)
        if item is None:
            return False
        item.expires_at = now / 1000 + max(5, lease_seconds)
        return True


def release_voice_reservation(reservation_id: str, workspace_id: str) -> bool:
    """Release a reservation that never became a worker-owned session."""

    settings = _registry_settings()
    if settings.redis_url:
        try:
            return bool(
                redis_client(settings.redis_url).eval(
                    _RELEASE_RESERVATION,
                    3,
                    _reservation_key(reservation_id),
                    _workspace_reservations_key(workspace_id),
                    INSTALLATION_RESERVATIONS_KEY,
                    reservation_id,
                )
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice capacity service is unavailable") from exc
    with _local_lock:
        return _local_reservations.pop(reservation_id, None) is not None


def admit_voice_session(
    session_id: str,
    workspace_id: str,
    *,
    workspace_limit: int,
    installation_limit: int,
    lease_seconds: int,
    stale_after_seconds: float = 20,
    candidate_ids: list[str] | None = None,
    generation_floor: int = 0,
) -> VoiceAdmission:
    settings = _registry_settings()
    lease_ms = max(5, lease_seconds) * 1000
    now = _now_ms()
    candidates = candidate_ids
    if candidates is None:
        candidates = [
            worker.worker_id for worker in list_workers(stale_after_seconds=stale_after_seconds)
        ]
    candidates = list(dict.fromkeys(candidates))
    if not candidates:
        raise VoiceAdmissionError("no_workers")
    if settings.redis_url:
        try:
            result = redis_client(settings.redis_url).eval(
                _ADMIT,
                7,
                _session_key(session_id),
                _workspace_sessions_key(workspace_id),
                INSTALLATION_SESSIONS_KEY,
                GENERATION_KEY,
                _reservation_key(session_id),
                _workspace_reservations_key(workspace_id),
                INSTALLATION_RESERVATIONS_KEY,
                now,
                lease_ms,
                workspace_limit,
                installation_limit,
                int(stale_after_seconds * 1000),
                session_id,
                workspace_id,
                len(candidates),
                *candidates,
                generation_floor,
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice capacity service is unavailable") from exc
        if not result or int(result[0]) != 1:
            reason = _text(result[1]) if result and len(result) > 1 else "worker_capacity"
            raise VoiceAdmissionError(reason)
        return VoiceAdmission(
            worker_id=_text(result[1]),
            url=_text(result[3]),
            generation=int(result[2]),
            lease_until=(now + lease_ms) / 1000,
        )
    with _local_lock:
        _prune_local(now / 1000)
        if session_id in _local_sessions:
            raise VoiceAdmissionError("already_owned")
        reservation = _local_reservations.get(session_id)
        if reservation is not None and reservation.workspace_id != workspace_id:
            raise VoiceAdmissionError("reservation_conflict")
        if reservation is None:
            workspace_count = sum(
                1 for item in _local_sessions.values() if item.workspace_id == workspace_id
            ) + sum(
                1 for item in _local_reservations.values() if item.workspace_id == workspace_id
            )
            if workspace_count >= workspace_limit:
                raise VoiceAdmissionError("workspace_capacity")
            if len(_local_sessions) + len(_local_reservations) >= installation_limit:
                raise VoiceAdmissionError("installation_capacity")
        if reservation is None:
            pool_capacity = sum(
                worker.capacity
                for worker in _local_workers.values()
                if not worker.draining and now / 1000 - worker.last_seen <= stale_after_seconds
            )
            if len(_local_sessions) + len(_local_reservations) >= pool_capacity:
                raise VoiceAdmissionError("worker_capacity")
        best: tuple[int, str, _LocalWorker] | None = None
        for worker_id in candidates:
            worker = _local_workers.get(worker_id)
            if worker is None:
                continue
            if now / 1000 - worker.last_seen > stale_after_seconds:
                continue
            if worker.draining:
                continue
            active = _local_active(worker_id)
            if active >= worker.capacity:
                continue
            if best is None or active < best[0]:
                best = (active, worker_id, worker)
        if best is None:
            raise VoiceAdmissionError("worker_capacity")
        if reservation is not None:
            _local_reservations.pop(session_id, None)
        global _local_generation
        _local_generation = max(_local_generation, generation_floor) + 1
        generation = _local_generation
        lease_until = now / 1000 + max(5, lease_seconds)
        _local_sessions[session_id] = _LocalSession(
            worker_id=best[1],
            workspace_id=workspace_id,
            generation=generation,
            lease_until=lease_until,
        )
        return VoiceAdmission(
            worker_id=best[1],
            url=best[2].url,
            generation=generation,
            lease_until=lease_until,
        )


def renew_voice_session(
    session_id: str,
    worker_id: str,
    generation: int,
    *,
    lease_seconds: int,
) -> bool:
    settings = _registry_settings()
    now_ms = _now_ms()
    lease_ms = max(5, lease_seconds) * 1000
    if settings.redis_url:
        try:
            result = redis_client(settings.redis_url).eval(
                _RENEW,
                1,
                _session_key(session_id),
                worker_id,
                generation,
                now_ms,
                lease_ms,
                session_id,
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice ownership service is unavailable") from exc
        return bool(result)
    with _local_lock:
        item = _local_sessions.get(session_id)
        if (
            item is None
            or item.worker_id != worker_id
            or item.generation != generation
            or item.lease_until <= now_ms / 1000
        ):
            return False
        item.lease_until = now_ms / 1000 + lease_ms / 1000
        return True


def release_voice_session(session_id: str, worker_id: str, generation: int) -> bool:
    settings = _registry_settings()
    if settings.redis_url:
        try:
            result = redis_client(settings.redis_url).eval(
                _RELEASE,
                1,
                _session_key(session_id),
                worker_id,
                generation,
                session_id,
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice ownership service is unavailable") from exc
        return bool(result)
    with _local_lock:
        item = _local_sessions.get(session_id)
        if item is None or item.worker_id != worker_id or item.generation != generation:
            return False
        _local_sessions.pop(session_id, None)
        return True


def verify_voice_session(session_id: str, worker_id: str, generation: int) -> bool:
    settings = _registry_settings()
    now = time.time()
    if settings.redis_url:
        try:
            data = redis_client(settings.redis_url).hmget(
                _session_key(session_id),
                "worker_id",
                "generation",
                "lease_until",
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice ownership service is unavailable") from exc
        if not data or not data[0]:
            return False
        return (
            (data[0].decode() if isinstance(data[0], bytes) else str(data[0])) == worker_id
            and int(data[1] or 0) == generation
            and int(data[2] or 0) / 1000 > now
        )
    with _local_lock:
        item = _local_sessions.get(session_id)
        return bool(
            item
            and item.worker_id == worker_id
            and item.generation == generation
            and item.lease_until > now
        )


def consume_assignment_proof(jti: str, *, ttl_seconds: int = 60) -> bool:
    settings = _registry_settings()
    now = time.time()
    key = PROOF_PREFIX + jti
    if settings.redis_url:
        try:
            return bool(
                redis_client(settings.redis_url).set(key, "1", nx=True, ex=max(5, ttl_seconds))
            )
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice assignment service is unavailable") from exc
    with _local_lock:
        _prune_local(now)
        if jti in _local_proofs:
            return False
        _local_proofs[jti] = now + max(5, ttl_seconds)
        return True


def worker_active_count(worker_id: str) -> int:
    settings = _registry_settings()
    if settings.redis_url:
        try:
            client = redis_client(settings.redis_url)
            key = _worker_sessions_key(worker_id)
            client.zremrangebyscore(key, "-inf", _now_ms())
            return int(client.zcard(key))
        except RedisError as exc:
            raise VoiceRegistryUnavailable("Voice capacity service is unavailable") from exc
    with _local_lock:
        _prune_local(time.time())
        return _local_active(worker_id)


def _local_active(worker_id: str) -> int:
    return sum(1 for item in _local_sessions.values() if item.worker_id == worker_id)


def _prune_local(now: float) -> None:
    for session_id, item in list(_local_sessions.items()):
        if item.lease_until <= now:
            _local_sessions.pop(session_id, None)
    for reservation_id, item in list(_local_reservations.items()):
        if item.expires_at <= now:
            _local_reservations.pop(reservation_id, None)
    for jti, expires_at in list(_local_proofs.items()):
        if expires_at <= now:
            _local_proofs.pop(jti, None)


def reset_local_voice_registry() -> None:
    global _local_generation
    with _local_lock:
        _local_workers.clear()
        _local_sessions.clear()
        _local_reservations.clear()
        _local_proofs.clear()
        _local_generation = 0
