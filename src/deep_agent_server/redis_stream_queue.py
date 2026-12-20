"""Redis Streams consumer-group queue for parallel Aegra run execution."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from redis import RedisError
from redis.exceptions import ResponseError
from sqlalchemy import update

from aegra_api.core.redis_manager import redis_manager
from aegra_api.services import lease_reaper as aegra_lease_reaper
from aegra_api.services import worker_executor as aegra_worker
from aegra_api.settings import settings

logger = structlog.get_logger(__name__)


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("Invalid integer setting; using default", setting=name, value=raw, default=default)
        return default


def _queue_key() -> str:
    return os.getenv("REDIS_WORKER_STREAM_KEY", "aegra:jobs:stream")


def _group_name() -> str:
    return os.getenv("REDIS_WORKER_GROUP", "aegra-workers")


def _marker_key(run_id: str) -> str:
    prefix = os.getenv("REDIS_WORKER_MARKER_PREFIX", "aegra:jobs:queued:")
    return f"{prefix}{run_id}"


async def _enqueue_run_id(run_id: str, *, reason: str = "submit") -> str:
    """Add a run to the durable stream and mark it discoverable by the reaper."""
    client = redis_manager.get_client()
    max_events = _int_env("REDIS_WORKER_STREAM_MAX_EVENTS", 100_000)
    marker_ttl = _int_env("REDIS_WORKER_MARKER_TTL_SECONDS", 86_400)
    pipe = client.pipeline()
    pipe.xadd(
        _queue_key(),
        {
            "run_id": run_id,
            "reason": reason,
            "enqueued_at": datetime.now(UTC).isoformat(),
        },
        maxlen=max_events,
        approximate=True,
    )
    pipe.set(_marker_key(run_id), "1", ex=marker_ttl)
    results = await pipe.execute()
    return str(results[0])


@dataclass(frozen=True, slots=True)
class StreamDelivery:
    message_id: str | None
    run_id: str


class RedisStreamWorkerExecutor(aegra_worker.WorkerExecutor):
    """Worker executor using XREADGROUP/XACK instead of BLPOP."""

    def __init__(self) -> None:
        super().__init__()
        self._stream_key = _queue_key()
        self._group = _group_name()
        self._claim_idle_ms = _int_env(
            "REDIS_WORKER_CLAIM_IDLE_MS",
            max(settings.worker.STUCK_PENDING_THRESHOLD_SECONDS, settings.worker.LEASE_DURATION_SECONDS * 3)
            * 1_000,
        )

    async def submit(self, job: Any) -> None:
        message_id = await _enqueue_run_id(job.identity.run_id)
        logger.info(
            "Enqueued run in Redis Stream",
            run_id=job.identity.run_id,
            stream=self._stream_key,
            message_id=message_id,
        )

    async def start(self) -> None:
        await self._ensure_consumer_group()
        await super().start()
        logger.info(
            "Redis Streams worker queue started",
            stream=self._stream_key,
            group=self._group,
            claim_idle_ms=self._claim_idle_ms,
        )

    async def _ensure_consumer_group(self) -> None:
        try:
            await redis_manager.get_client().xgroup_create(
                self._stream_key,
                self._group,
                id="0-0",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def _worker_loop(self, worker_name: str) -> None:
        n_jobs = settings.worker.N_JOBS_PER_WORKER
        if n_jobs <= 0:
            raise ValueError(f"N_JOBS_PER_WORKER must be >= 1, got {n_jobs}")

        semaphore = asyncio.Semaphore(n_jobs)
        logger.info("Redis Stream worker started", worker=worker_name, max_concurrent=n_jobs)

        while self._running:
            acquired = False
            try:
                await semaphore.acquire()
                acquired = True
                if not self._running:
                    semaphore.release()
                    break

                delivery = await self._dequeue_delivery(worker_name)
                if delivery is None:
                    semaphore.release()
                    continue

                if not aegra_worker._is_valid_run_id(delivery.run_id):
                    logger.warning("Invalid run_id in Redis Stream; acknowledging", value=delivery.run_id[:64])
                    await self._ack_delivery(delivery)
                    semaphore.release()
                    continue

                if not self._running:
                    await _enqueue_run_id(delivery.run_id, reason="shutdown-handoff")
                    await self._ack_delivery(delivery)
                    semaphore.release()
                    break

                task = asyncio.create_task(
                    self._execute_delivery(delivery, worker_name, semaphore),
                )
                self._job_tasks[task] = delivery.run_id
                task.add_done_callback(lambda completed: self._job_tasks.pop(completed, None))
                acquired = False  # child task owns the semaphore release

            except asyncio.CancelledError:
                if acquired:
                    semaphore.release()
                break
            except Exception:
                if acquired:
                    semaphore.release()
                logger.exception("Unexpected Redis Stream worker error", worker=worker_name)
                await asyncio.sleep(1)

        logger.info("Redis Stream worker stopped", worker=worker_name)

    async def _execute_delivery(
        self,
        delivery: StreamDelivery,
        worker_name: str,
        semaphore: asyncio.Semaphore,
    ) -> None:
        try:
            await super()._execute_and_release(delivery.run_id, worker_name, semaphore)
        finally:
            await self._ack_delivery(delivery)

    async def _dequeue_delivery(self, worker_name: str) -> StreamDelivery | None:
        try:
            claimed = await redis_manager.get_client().xautoclaim(
                self._stream_key,
                self._group,
                worker_name,
                min_idle_time=self._claim_idle_ms,
                start_id="0-0",
                count=1,
            )
            claimed_entries = claimed[1] if claimed and len(claimed) > 1 else []
            if claimed_entries:
                return self._parse_entry(claimed_entries[0])

            batches = await redis_manager.get_blocking_client().xreadgroup(
                self._group,
                worker_name,
                {self._stream_key: ">"},
                count=1,
                block=settings.worker.BLPOP_TIMEOUT_SECONDS * 1_000,
            )
            if not batches:
                return None
            return self._parse_entry(batches[0][1][0])
        except RedisError as exc:
            logger.warning("Redis XREADGROUP failed; falling back to Postgres", error=str(exc))
            await asyncio.sleep(settings.worker.POSTGRES_POLL_INTERVAL_SECONDS)
            run_id = await self._poll_postgres()
            return StreamDelivery(None, run_id) if run_id else None

    @staticmethod
    def _parse_entry(entry: tuple[str, dict[str, str]]) -> StreamDelivery:
        message_id, fields = entry
        return StreamDelivery(str(message_id), fields.get("run_id", ""))

    async def _ack_delivery(self, delivery: StreamDelivery) -> None:
        if delivery.message_id is None:
            return
        try:
            pipe = redis_manager.get_client().pipeline()
            pipe.xack(self._stream_key, self._group, delivery.message_id)
            pipe.delete(_marker_key(delivery.run_id))
            await pipe.execute()
        except RedisError:
            # Leaving the message pending is intentional: XAUTOCLAIM will
            # redeliver it, while the PostgreSQL lease prevents double work.
            logger.exception(
                "Failed to acknowledge Redis Stream delivery",
                run_id=delivery.run_id,
                message_id=delivery.message_id,
            )


async def _stream_push_back(run_id: str) -> None:
    try:
        await _enqueue_run_id(run_id, reason="push-back")
    except RedisError:
        logger.warning("Could not return run to Redis Stream", run_id=run_id)


async def _stream_requeue_drained_runs(run_ids: list[str]) -> None:
    maker = aegra_worker._get_session_maker()
    async with maker() as session:
        result = await session.execute(
            update(aegra_worker.RunORM)
            .where(
                aegra_worker.RunORM.run_id.in_(run_ids),
                aegra_worker.RunORM.status.in_(["running", "pending"]),
            )
            .values(status="pending", claimed_by=None, lease_expires_at=None)
            .returning(aegra_worker.RunORM.run_id)
        )
        reset_ids = [row[0] for row in result.fetchall()]
        await session.commit()

    for run_id in reset_ids:
        try:
            await _enqueue_run_id(run_id, reason="drain-requeue")
        except RedisError:
            logger.warning("Drain requeue failed; lease reaper will recover", run_id=run_id)


async def _stream_missing_from_queue(run_ids: list[str]) -> list[str]:
    try:
        pipe = redis_manager.get_client().pipeline()
        for run_id in run_ids:
            pipe.exists(_marker_key(run_id))
        present = await pipe.execute()
    except RedisError:
        logger.warning("Redis unavailable while checking queue markers", run_ids=run_ids)
        return []
    return [run_id for run_id, exists in zip(run_ids, present, strict=True) if not exists]


async def _stream_reenqueue(run_ids: list[str]) -> list[str]:
    pushed: list[str] = []
    for run_id in run_ids:
        try:
            await _enqueue_run_id(run_id, reason="lease-reaper")
            pushed.append(run_id)
            logger.info("Re-enqueued recovered run in Redis Stream", run_id=run_id)
        except RedisError:
            logger.warning("Redis unavailable during stream re-enqueue", run_ids=run_ids[len(pushed) :])
            break
    return pushed


def install_redis_stream_queue() -> None:
    """Patch Aegra's executor and reaper before the global executor is built."""
    aegra_worker.WorkerExecutor = RedisStreamWorkerExecutor
    aegra_worker._push_back = _stream_push_back
    aegra_worker._requeue_drained_runs = _stream_requeue_drained_runs
    aegra_lease_reaper.LeaseReaper._missing_from_queue = staticmethod(_stream_missing_from_queue)
    aegra_lease_reaper.LeaseReaper._reenqueue = staticmethod(_stream_reenqueue)

