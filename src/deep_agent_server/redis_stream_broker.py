"""Redis Streams transport for Aegra SSE events.

Aegra 0.13 uses Pub/Sub for live events and a Redis List for replay. This
module replaces only the per-run event broker with a Redis Stream. Each SSE
connection uses XREAD with its own cursor, so events are fanned out to every
connected client without consumer groups. XRANGE provides reconnect replay.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
from collections.abc import AsyncIterator
from typing import Any

import structlog
from redis import RedisError
from redis.exceptions import ResponseError

from aegra_api.core.redis_manager import redis_manager
from aegra_api.core.serializers import GeneralSerializer
from aegra_api.services.base_broker import REPLAY_RETENTION_SECONDS, BaseRunBroker
from aegra_api.services import redis_broker as aegra_redis_broker
from aegra_api.utils import extract_event_sequence

logger = structlog.get_logger(__name__)
serializer = GeneralSerializer()

DEFAULT_MAX_EVENTS = 10_000
DEFAULT_BLOCK_MS = 1_000
MAX_WRITE_ATTEMPTS = 3


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("Invalid integer setting; using default", setting=name, value=raw, default=default)
        return default


def _serialize(payload: Any) -> str:
    return json.dumps(payload, default=serializer.serialize, separators=(",", ":"))


def _deserialize(raw: str) -> Any:
    value = json.loads(raw)
    if isinstance(value, list) and value and isinstance(value[0], str):
        return tuple(value)
    return value


def _is_end(payload: Any) -> bool:
    return isinstance(payload, tuple) and bool(payload) and payload[0] == "end"


def _backoff(attempt: int) -> float:
    base = min(0.25 * (2**attempt), 5.0)
    return base + random.uniform(0, base * 0.2)  # noqa: S311


class RedisStreamRunBroker(BaseRunBroker):
    """One Aegra run backed by one Redis Stream."""

    def __init__(
        self,
        run_id: str,
        stream_key: str,
        *,
        max_events: int,
        ttl_seconds: int,
        block_ms: int,
    ) -> None:
        self.run_id = run_id
        self.stream_key = stream_key
        self.max_events = max_events
        self.ttl_seconds = ttl_seconds
        self.block_ms = block_ms
        self._finished = False
        self._write_lock = asyncio.Lock()

    async def put(self, event_id: str, payload: Any, *, resumable: bool = True) -> None:
        if self._finished:
            logger.warning("Ignoring event for finished Redis Stream", run_id=self.run_id, event_id=event_id)
            return

        sequence = extract_event_sequence(event_id)
        redis_id = f"{sequence}-0" if sequence > 0 else "*"
        fields = {
            "event_id": event_id,
            "payload": _serialize(payload),
            "resumable": "1" if resumable else "0",
        }

        async with self._write_lock:
            await self._xadd_with_retry(redis_id, fields)
            if _is_end(payload):
                self._finished = True

    async def _xadd_with_retry(self, redis_id: str, fields: dict[str, str]) -> None:
        client = redis_manager.get_client()
        for attempt in range(MAX_WRITE_ATTEMPTS):
            try:
                await client.xadd(
                    self.stream_key,
                    fields,
                    id=redis_id,
                    maxlen=self.max_events,
                    approximate=True,
                )
                await client.expire(self.stream_key, self.ttl_seconds)
                return
            except ResponseError:
                # An explicit stream ID makes retries idempotent. If XADD was
                # applied before a connection timeout, the retry sees an ID
                # collision; matching data means the original write succeeded.
                if redis_id != "*" and await self._entry_matches(redis_id, fields["event_id"]):
                    await client.expire(self.stream_key, self.ttl_seconds)
                    return
                raise
            except RedisError:
                if attempt + 1 >= MAX_WRITE_ATTEMPTS:
                    raise
                await asyncio.sleep(_backoff(attempt))

    async def _entry_matches(self, redis_id: str, event_id: str) -> bool:
        entries = await redis_manager.get_client().xrange(self.stream_key, min=redis_id, max=redis_id, count=1)
        return bool(entries and entries[0][1].get("event_id") == event_id)

    async def aiter(self) -> AsyncIterator[tuple[str, Any]]:
        """Tail the stream using an independent cursor for this SSE client."""
        cursor = "0-0"
        attempt = 0

        while True:
            try:
                batches = await redis_manager.get_client().xread(
                    {self.stream_key: cursor},
                    count=100,
                    block=self.block_ms,
                )
                attempt = 0
                if not batches:
                    if self._finished:
                        return
                    continue

                for _stream_name, entries in batches:
                    for redis_id, fields in entries:
                        cursor = redis_id
                        event_id = fields.get("event_id")
                        raw_payload = fields.get("payload")
                        if not event_id or raw_payload is None:
                            logger.warning("Skipping malformed Redis Stream event", stream=self.stream_key)
                            continue
                        payload = _deserialize(raw_payload)
                        yield event_id, payload
                        if _is_end(payload):
                            self._finished = True
                            return
            except RedisError as exc:
                delay = _backoff(attempt)
                attempt += 1
                logger.warning(
                    "Redis Stream read failed; reconnecting",
                    run_id=self.run_id,
                    delay=delay,
                    error=str(exc),
                )
                await asyncio.sleep(delay)

    async def replay(self, last_event_id: str | None) -> list[tuple[str, Any]]:
        """Replay resumable entries after the SSE Last-Event-ID cursor."""
        sequence = extract_event_sequence(last_event_id) if last_event_id else 0
        start = f"({sequence}-0" if sequence > 0 else "-"
        try:
            entries = await redis_manager.get_client().xrange(
                self.stream_key,
                min=start,
                max="+",
                count=self.max_events,
            )
        except RedisError as exc:
            logger.error("Redis Stream replay failed", run_id=self.run_id, error=str(exc))
            return []

        result: list[tuple[str, Any]] = []
        for _redis_id, fields in entries:
            if fields.get("resumable", "1") != "1":
                continue
            event_id = fields.get("event_id")
            raw_payload = fields.get("payload")
            if not event_id or raw_payload is None:
                continue
            payload = _deserialize(raw_payload)
            result.append((event_id, payload))
            if _is_end(payload):
                self._finished = True
        return result

    def mark_finished(self) -> None:
        self._finished = True

    def is_finished(self) -> bool:
        return self._finished


class RedisStreamBrokerManager(aegra_redis_broker.RedisBrokerManager):
    """Aegra broker manager that creates Redis Stream run brokers."""

    def __init__(self) -> None:
        super().__init__()
        self._stream_prefix = os.getenv("REDIS_STREAM_PREFIX", "aegra:sse:")
        self._stream_max_events = _int_env("REDIS_STREAM_MAX_EVENTS", DEFAULT_MAX_EVENTS)
        self._stream_ttl_seconds = _int_env(
            "REDIS_STREAM_TTL_SECONDS",
            REPLAY_RETENTION_SECONDS,
        )
        self._stream_block_ms = _int_env("REDIS_STREAM_BLOCK_MS", DEFAULT_BLOCK_MS)

    def _make_broker(self, run_id: str) -> RedisStreamRunBroker:
        return RedisStreamRunBroker(
            run_id,
            f"{self._stream_prefix}{run_id}",
            max_events=self._stream_max_events,
            ttl_seconds=self._stream_ttl_seconds,
            block_ms=self._stream_block_ms,
        )

    async def start(self) -> None:
        await super().start()
        logger.info(
            "Redis Streams SSE broker started",
            stream_prefix=self._stream_prefix,
            max_events=self._stream_max_events,
            ttl_seconds=self._stream_ttl_seconds,
        )


def install_redis_stream_broker() -> None:
    """Patch Aegra's broker factory before ``aegra_api.main`` is imported."""
    aegra_redis_broker.RedisBrokerManager = RedisStreamBrokerManager

