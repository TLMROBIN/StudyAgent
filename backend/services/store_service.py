from __future__ import annotations

from abc import ABC, abstractmethod
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from threading import Lock
from time import time
from uuid import uuid4

import redis

from backend.config import Settings, get_settings

logger = logging.getLogger(__name__)


@dataclass
class StoredValue:
    value: str
    expires_at: datetime | None = None


@dataclass(frozen=True)
class QuotaCounterKey:
    key: str
    limit: int


@dataclass
class QuotaCounterSnapshot:
    key: str
    limit: int
    used: int
    remaining: int


@dataclass
class QuotaReservationResult:
    allowed: bool
    reservation_key: str
    amount: int
    exceeded_key: str | None = None
    snapshots: list[QuotaCounterSnapshot] | None = None


@dataclass
class QuotaReservationRecord:
    keys: list[str]
    amount: int
    expires_at: datetime | None
    reconciled: bool = False
    released: bool = False


class BaseStore(ABC):
    backend_name = "base"
    is_distributed = False

    @abstractmethod
    def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None: ...

    @abstractmethod
    def get(self, key: str) -> str | None: ...

    @abstractmethod
    def take(self, key: str) -> str | None: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def delete_if_equal(self, key: str, expected: str) -> None: ...

    @abstractmethod
    def publish_family(
        self, current: str, members: str, refresh: str, access: str, previous_refresh: str,
        previous: str | None, family: str, ttl: int, due_ms: int | None = None,
    ) -> bool: ...

    @abstractmethod
    def retain_family(self, current: str, refresh: str, family: str, expected: str, value: str) -> bool: ...

    @staticmethod
    def delivery_tombstone(family: str) -> str:
        return f"handoff_revoked:{family}"

    @abstractmethod
    def stage_delivery_member(self, members: str, family: str, due_ms: int) -> bool: ...

    @abstractmethod
    def revoke_delivery(
        self, current: str, members: str, refresh: str, access: str, family: str, ttl: int,
    ) -> None: ...

    @abstractmethod
    def sadd(self, key: str, value: str) -> None: ...

    @abstractmethod
    def srem(self, key: str, value: str) -> None: ...

    @abstractmethod
    def smembers(self, key: str) -> set[str]: ...

    @abstractmethod
    def delete_set(self, key: str) -> None: ...

    @abstractmethod
    def hit_sliding_window(self, key: str, limit: int, window_seconds: int) -> bool: ...

    @abstractmethod
    def reserve_quota(
        self,
        keys: list[QuotaCounterKey],
        reservation_key: str,
        amount: int,
        ttl_seconds: int,
    ) -> QuotaReservationResult: ...

    @abstractmethod
    def release_quota(self, reservation_key: str) -> None: ...

    @abstractmethod
    def reconcile_quota(self, reservation_key: str, actual_amount: int) -> QuotaReservationResult: ...

    @abstractmethod
    def quota_snapshot(self, keys: list[QuotaCounterKey]) -> list[QuotaCounterSnapshot]: ...

    def health_snapshot(self) -> dict[str, str | bool]:
        return {"backend": self.backend_name, "distributed": self.is_distributed}


class MemoryStore(BaseStore):
    backend_name = "memory"
    is_distributed = False

    def __init__(self) -> None:
        self._values: dict[str, StoredValue] = {}
        self._sets: dict[str, set[str]] = {}
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._quota_counters: dict[str, int] = defaultdict(int)
        self._quota_expiries: dict[str, datetime] = {}
        self._quota_reservations: dict[str, QuotaReservationRecord] = {}
        self._lock = Lock()

    def _cleanup_if_expired(self, key: str) -> None:
        stored = self._values.get(key)
        if not stored or not stored.expires_at:
            return
        if stored.expires_at <= datetime.now(UTC):
            self._values.pop(key, None)

    def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds) if ttl_seconds else None
        with self._lock:
            self._values[key] = StoredValue(value=value, expires_at=expires_at)

    def get(self, key: str) -> str | None:
        with self._lock:
            self._cleanup_if_expired(key)
            stored = self._values.get(key)
            return stored.value if stored else None

    def take(self, key: str) -> str | None:
        with self._lock:
            self._cleanup_if_expired(key)
            stored = self._values.pop(key, None)
            return stored.value if stored else None

    def delete(self, key: str) -> None:
        with self._lock:
            self._values.pop(key, None)

    def delete_if_equal(self, key: str, expected: str) -> None:
        with self._lock:
            if key in self._values and self._values[key].value == expected:
                del self._values[key]

    def _delivery_blocked(self, members: str, family: str, due_ms: int) -> bool:
        marker = self.delivery_tombstone(family)
        self._cleanup_if_expired(marker)
        if int(time() * 1000) >= due_ms or marker in self._values:
            if members in self._sets:
                self._sets[members].discard(family)
            return True
        return False

    def stage_delivery_member(self, members: str, family: str, due_ms: int) -> bool:
        # A sweep must not land between the tombstone check and the non-expiring add.
        with self._lock:
            if self._delivery_blocked(members, family, due_ms):
                return False
            self._sets.setdefault(members, set()).add(family)
            return True

    def publish_family(
        self, current: str, members: str, refresh: str, access: str, previous_refresh: str,
        previous: str | None, family: str, ttl: int, due_ms: int | None = None,
    ) -> bool:
        with self._lock:
            if due_ms is not None and self._delivery_blocked(members, family, due_ms):
                return False
            for key in (current, refresh, access):
                self._cleanup_if_expired(key)
            active = self._values.get(current)
            if (active.value if active else None) != previous:
                return False
            if refresh not in self._values or access not in self._values or family not in self._sets.get(members, ()):
                return False
            if previous and previous != family:
                self._values.pop(previous_refresh, None)
                self._sets[members].discard(previous)
            self._values[current] = StoredValue(family, datetime.now(UTC) + timedelta(seconds=ttl))
            return True

    def revoke_delivery(
        self, current: str, members: str, refresh: str, access: str, family: str, ttl: int,
    ) -> None:
        with self._lock:
            self._values[self.delivery_tombstone(family)] = StoredValue("1", datetime.now(UTC) + timedelta(seconds=ttl))
            if current in self._values and self._values[current].value == family:
                del self._values[current]
            self._values.pop(refresh, None)
            self._values.pop(access, None)
            if members in self._sets:
                self._sets[members].discard(family)

    def retain_family(self, current: str, refresh: str, family: str, expected: str, value: str) -> bool:
        with self._lock:
            for key in (current, refresh):
                self._cleanup_if_expired(key)
            active = self._values.get(current)
            record = self._values.get(refresh)
            if not active or active.value != family or not record or record.value != expected:
                return False
            self._values[refresh] = StoredValue(value, record.expires_at)
            return True

    def sadd(self, key: str, value: str) -> None:
        with self._lock:
            self._sets.setdefault(key, set()).add(value)

    def srem(self, key: str, value: str) -> None:
        with self._lock:
            if key in self._sets:
                self._sets[key].discard(value)

    def smembers(self, key: str) -> set[str]:
        with self._lock:
            return set(self._sets.get(key, set()))

    def delete_set(self, key: str) -> None:
        with self._lock:
            self._sets.pop(key, None)

    def hit_sliding_window(self, key: str, limit: int, window_seconds: int) -> bool:
        with self._lock:
            bucket = self._hits[key]
            now = time()
            while bucket and now - bucket[0] > window_seconds:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True

    def _cleanup_quota_key(self, key: str) -> None:
        expires_at = self._quota_expiries.get(key)
        if expires_at and expires_at <= datetime.now(UTC):
            self._quota_counters.pop(key, None)
            self._quota_expiries.pop(key, None)

    def _cleanup_reservation(self, reservation_key: str) -> None:
        record = self._quota_reservations.get(reservation_key)
        if record and record.expires_at and record.expires_at <= datetime.now(UTC):
            self._quota_reservations.pop(reservation_key, None)

    def reserve_quota(
        self,
        keys: list[QuotaCounterKey],
        reservation_key: str,
        amount: int,
        ttl_seconds: int,
    ) -> QuotaReservationResult:
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
        with self._lock:
            self._cleanup_reservation(reservation_key)
            existing = self._quota_reservations.get(reservation_key)
            if existing and existing.reconciled:
                snapshots = self._quota_snapshot_unlocked(keys)
                return QuotaReservationResult(False, reservation_key, amount, exceeded_key=reservation_key, snapshots=snapshots)
            if existing and not existing.released:
                snapshots = self._quota_snapshot_unlocked(keys)
                return QuotaReservationResult(True, reservation_key, existing.amount, snapshots=snapshots)

            for item in keys:
                self._cleanup_quota_key(item.key)
                if self._quota_counters[item.key] + amount > item.limit:
                    snapshots = [
                        QuotaCounterSnapshot(
                            key=key.key,
                            limit=key.limit,
                            used=self._quota_counters[key.key],
                            remaining=max(0, key.limit - self._quota_counters[key.key]),
                        )
                        for key in keys
                    ]
                    return QuotaReservationResult(
                        False,
                        reservation_key,
                        amount,
                        exceeded_key=item.key,
                        snapshots=snapshots,
                    )

            for item in keys:
                self._quota_counters[item.key] += amount
                self._quota_expiries[item.key] = expires_at
            self._quota_reservations[reservation_key] = QuotaReservationRecord(
                keys=[item.key for item in keys],
                amount=amount,
                expires_at=expires_at,
            )
            return QuotaReservationResult(True, reservation_key, amount, snapshots=self._quota_snapshot_unlocked(keys))

    def release_quota(self, reservation_key: str) -> None:
        with self._lock:
            self._cleanup_reservation(reservation_key)
            record = self._quota_reservations.get(reservation_key)
            if not record or record.released or record.reconciled:
                return
            for key in record.keys:
                self._cleanup_quota_key(key)
            if any(key not in self._quota_counters or self._quota_counters[key] < record.amount for key in record.keys):
                return
            for key in record.keys:
                self._quota_counters[key] -= record.amount
            record.released = True

    def reconcile_quota(self, reservation_key: str, actual_amount: int) -> QuotaReservationResult:
        with self._lock:
            self._cleanup_reservation(reservation_key)
            record = self._quota_reservations.get(reservation_key)
            denied = QuotaReservationResult(False, reservation_key, actual_amount, exceeded_key=reservation_key)
            if not record or record.released:
                return denied
            for key in record.keys:
                self._cleanup_quota_key(key)
            if any(key not in self._quota_counters or self._quota_counters[key] < record.amount for key in record.keys):
                return denied
            if record.reconciled:
                if record.amount != actual_amount:
                    return denied
            else:
                delta = actual_amount - record.amount
                for key in record.keys:
                    self._quota_counters[key] += delta
            record.amount = actual_amount
            record.reconciled = True
            keys = [QuotaCounterKey(key=key, limit=max(self._quota_counters.get(key, 0), actual_amount)) for key in record.keys]
            return QuotaReservationResult(True, reservation_key, actual_amount, snapshots=self._quota_snapshot_unlocked(keys))

    def _quota_snapshot_unlocked(self, keys: list[QuotaCounterKey]) -> list[QuotaCounterSnapshot]:
        snapshots: list[QuotaCounterSnapshot] = []
        for item in keys:
            self._cleanup_quota_key(item.key)
            used = self._quota_counters.get(item.key, 0)
            snapshots.append(
                QuotaCounterSnapshot(
                    key=item.key,
                    limit=item.limit,
                    used=used,
                    remaining=max(0, item.limit - used),
                )
            )
        return snapshots

    def quota_snapshot(self, keys: list[QuotaCounterKey]) -> list[QuotaCounterSnapshot]:
        with self._lock:
            return self._quota_snapshot_unlocked(keys)


class RedisStore(BaseStore):
    backend_name = "redis"
    is_distributed = True
    _DELETE_IF_EQUAL = """
    if redis.call('GET', KEYS[1]) == ARGV[1] then
      return redis.call('DEL', KEYS[1])
    end
    return 0
    """
    _RETAIN_FAMILY = """
    if redis.call('GET', KEYS[1]) ~= ARGV[1] or redis.call('GET', KEYS[2]) ~= ARGV[2] then
      return 0
    end
    redis.call('SET', KEYS[2], ARGV[3], 'KEEPTTL')
    return 1
    """
    _REVOKE_DELIVERY = """
    redis.call('SET', KEYS[5], '1', 'EX', ARGV[2])
    if redis.call('GET', KEYS[1]) == ARGV[1] then
      redis.call('DEL', KEYS[1])
    end
    redis.call('DEL', KEYS[3], KEYS[4])
    redis.call('SREM', KEYS[2], ARGV[1])
    return 1
    """
    _DELIVERY_GUARD = """
    local function blocked(members, marker, family, due)
      local clock = redis.call('TIME')
      local ms = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
      if ms >= tonumber(due) or redis.call('EXISTS', marker) == 1 then
        redis.call('SREM', members, family)
        return true
      end
      return false
    end
    """
    _STAGE_DELIVERY_MEMBER = _DELIVERY_GUARD + """
    if blocked(KEYS[1], KEYS[2], ARGV[1], ARGV[2]) then return 0 end
    redis.call('SADD', KEYS[1], ARGV[1])
    return 1
    """
    _PUBLISH_FAMILY = _DELIVERY_GUARD + """
    if ARGV[4] ~= '' and blocked(KEYS[2], KEYS[6], ARGV[2], ARGV[4]) then
      return 0
    end
    if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1]
      or redis.call('EXISTS', KEYS[3], KEYS[4]) ~= 2
      or redis.call('SISMEMBER', KEYS[2], ARGV[2]) ~= 1 then
      return 0
    end
    if ARGV[1] ~= '' and ARGV[1] ~= ARGV[2] then
      redis.call('DEL', KEYS[5])
      redis.call('SREM', KEYS[2], ARGV[1])
    end
    redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
    return 1
    """
    _RATE_LIMIT_SCRIPT = """
    local key = KEYS[1]
    local now_ms = tonumber(ARGV[1])
    local window_ms = tonumber(ARGV[2])
    local limit = tonumber(ARGV[3])
    local member = ARGV[4]
    redis.call('ZREMRANGEBYSCORE', key, 0, now_ms - window_ms)
    local count = redis.call('ZCARD', key)
    if count >= limit then
      redis.call('EXPIRE', key, math.max(1, math.ceil(window_ms / 1000)))
      return 0
    end
    redis.call('ZADD', key, now_ms, member)
    redis.call('EXPIRE', key, math.max(1, math.ceil(window_ms / 1000)))
    return 1
    """
    _RESERVE_QUOTA_SCRIPT = """
    local reservation_key = KEYS[1]
    local amount = tonumber(ARGV[1])
    local ttl = tonumber(ARGV[2])
    local existing = redis.call('GET', reservation_key)
    if existing then
      local record = cjson.decode(existing)
      if record.reconciled then
        return {0, reservation_key, ''}
      end
      if not record.released then
        return {1, '', existing}
      end
    end
    local key_count = tonumber(ARGV[3])
    for i = 1, key_count do
      local counter_key = KEYS[i + 1]
      local limit = tonumber(ARGV[3 + i])
      local current = tonumber(redis.call('GET', counter_key) or '0')
      if current + amount > limit then
        return {0, counter_key, ''}
      end
    end
    local keys = {}
    for i = 1, key_count do
      local counter_key = KEYS[i + 1]
      redis.call('INCRBY', counter_key, amount)
      redis.call('EXPIRE', counter_key, ttl)
      keys[i] = counter_key
    end
    local payload = cjson.encode({keys=keys, amount=amount, reconciled=false, released=false})
    redis.call('SET', reservation_key, payload, 'EX', ttl)
    return {1, '', payload}
    """

    _FINISH_QUOTA_SCRIPT = """
    local reservation_key = KEYS[1]
    local raw = redis.call('GET', reservation_key)
    if not raw then return {0, 0} end
    local record = cjson.decode(raw)
    if record.released then return {0, 0} end
    local releasing = ARGV[1] == 'release'
    local amount = tonumber(ARGV[2])
    if record.reconciled and releasing then return {0, 0} end
    -- A missing or reset counter cannot prove the original reservation was applied.
    for _, key in pairs(record.keys) do
      local count = tonumber(redis.call('GET', key))
      if not count or count < record.amount then return {0, 0} end
    end
    if record.reconciled then
      if record.amount == amount then return {1, amount} end
      return {0, 0}
    end
    local delta = amount - record.amount
    for _, key in pairs(record.keys) do
      redis.call('INCRBY', key, delta)
    end
    if releasing then
      record.released = true
    else
      record.amount = amount
      record.reconciled = true
    end
    redis.call('SET', reservation_key, cjson.encode(record), 'KEEPTTL')
    return {1, amount}
    """

    def __init__(self, redis_url: str, prefix: str, connect_timeout_seconds: float = 1.0) -> None:
        self.prefix = prefix
        self.client = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=connect_timeout_seconds,
            socket_timeout=connect_timeout_seconds,
        )
        self._rate_limit_script = self.client.register_script(self._RATE_LIMIT_SCRIPT)
        self._reserve_quota_script = self.client.register_script(self._RESERVE_QUOTA_SCRIPT)
        self._finish_quota_script = self.client.register_script(self._FINISH_QUOTA_SCRIPT)
        self._delete_if_equal = self.client.register_script(self._DELETE_IF_EQUAL)
        self._stage_delivery_member = self.client.register_script(self._STAGE_DELIVERY_MEMBER)
        self._publish_family = self.client.register_script(self._PUBLISH_FAMILY)
        self._retain_family = self.client.register_script(self._RETAIN_FAMILY)
        self._revoke_delivery = self.client.register_script(self._REVOKE_DELIVERY)

    def ping(self) -> None:
        self.client.ping()

    def _key(self, key: str) -> str:
        return f"{self.prefix}:{key}"

    def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        self.client.set(self._key(key), value, ex=ttl_seconds)

    def get(self, key: str) -> str | None:
        value = self.client.get(self._key(key))
        return str(value) if value is not None else None

    def take(self, key: str) -> str | None:
        value = self.client.getdel(self._key(key))
        return str(value) if value is not None else None

    def delete(self, key: str) -> None:
        self.client.delete(self._key(key))

    def delete_if_equal(self, key: str, expected: str) -> None:
        self._delete_if_equal(keys=[self._key(key)], args=[expected])

    def stage_delivery_member(self, members: str, family: str, due_ms: int) -> bool:
        keys = [self._key(members), self._key(self.delivery_tombstone(family))]
        return bool(self._stage_delivery_member(keys=keys, args=[family, due_ms]))

    def publish_family(
        self, current: str, members: str, refresh: str, access: str, previous_refresh: str,
        previous: str | None, family: str, ttl: int, due_ms: int | None = None,
    ) -> bool:
        keys = [self._key(k) for k in (current, members, refresh, access, previous_refresh)]
        if due_ms is not None:
            keys.append(self._key(self.delivery_tombstone(family)))
        return bool(self._publish_family(keys=keys, args=[previous or "", family, ttl, due_ms if due_ms is not None else ""]))

    def revoke_delivery(
        self, current: str, members: str, refresh: str, access: str, family: str, ttl: int,
    ) -> None:
        keys = [self._key(k) for k in (current, members, refresh, access, self.delivery_tombstone(family))]
        self._revoke_delivery(keys=keys, args=[family, ttl])

    def retain_family(self, current: str, refresh: str, family: str, expected: str, value: str) -> bool:
        return bool(self._retain_family(
            keys=[self._key(current), self._key(refresh)], args=[family, expected, value],
        ))

    def sadd(self, key: str, value: str) -> None:
        self.client.sadd(self._key(key), value)

    def srem(self, key: str, value: str) -> None:
        self.client.srem(self._key(key), value)

    def smembers(self, key: str) -> set[str]:
        return {str(item) for item in self.client.smembers(self._key(key))}

    def delete_set(self, key: str) -> None:
        self.client.delete(self._key(key))

    def hit_sliding_window(self, key: str, limit: int, window_seconds: int) -> bool:
        now_ms = int(time() * 1000)
        member = f"{now_ms}:{uuid4().hex}"
        result = self._rate_limit_script(
            keys=[self._key(f"ratelimit:{key}")],
            args=[now_ms, int(window_seconds * 1000), limit, member],
        )
        return bool(int(result))

    def reserve_quota(
        self,
        keys: list[QuotaCounterKey],
        reservation_key: str,
        amount: int,
        ttl_seconds: int,
    ) -> QuotaReservationResult:
        redis_keys = [self._key(reservation_key), *[self._key(item.key) for item in keys]]
        args = [amount, ttl_seconds, len(keys), *[item.limit for item in keys]]
        result = self._reserve_quota_script(keys=redis_keys, args=args)
        allowed = bool(int(result[0]))
        exceeded_key = str(result[1]) if result[1] else None
        snapshots = self.quota_snapshot(keys)
        return QuotaReservationResult(allowed, reservation_key, amount, exceeded_key=exceeded_key, snapshots=snapshots)

    def release_quota(self, reservation_key: str) -> None:
        self._finish_quota_script(keys=[self._key(reservation_key)], args=["release", 0])

    def reconcile_quota(self, reservation_key: str, actual_amount: int) -> QuotaReservationResult:
        allowed, amount = self._finish_quota_script(
            keys=[self._key(reservation_key)], args=["reconcile", actual_amount],
        )
        return QuotaReservationResult(
            bool(allowed), reservation_key, amount if allowed else actual_amount,
            exceeded_key=None if allowed else reservation_key,
        )

    def quota_snapshot(self, keys: list[QuotaCounterKey]) -> list[QuotaCounterSnapshot]:
        if not keys:
            return []
        values = self.client.mget([self._key(item.key) for item in keys])
        snapshots: list[QuotaCounterSnapshot] = []
        for item, raw in zip(keys, values, strict=True):
            used = int(raw or 0)
            snapshots.append(QuotaCounterSnapshot(item.key, item.limit, used, max(0, item.limit - used)))
        return snapshots

    def health_snapshot(self) -> dict[str, str | bool]:
        return {
            "backend": self.backend_name,
            "distributed": self.is_distributed,
            "prefix": self.prefix,
        }


def build_store(settings: Settings | None = None) -> BaseStore:
    settings = settings or get_settings()
    try:
        redis_store = RedisStore(
            redis_url=settings.redis_url,
            prefix=settings.redis_key_prefix,
            connect_timeout_seconds=settings.redis_connect_timeout_seconds,
        )
        redis_store.ping()
        logger.info("Using Redis-backed store")
        return redis_store
    except Exception as exc:
        logger.warning("Redis unavailable, falling back to in-memory store: %s", exc)
        return MemoryStore()


store = build_store()
