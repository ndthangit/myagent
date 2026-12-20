"""Integration test for the Redis Streams worker consumer group."""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

os.environ["REDIS_BROKER_ENABLED"] = "true"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ["REDIS_WORKER_STREAM_KEY"] = "test:aegra:jobs:stream"
os.environ["REDIS_WORKER_GROUP"] = "test-aegra-workers"
os.environ["REDIS_WORKER_MARKER_PREFIX"] = "test:aegra:jobs:queued:"

from aegra_api.core.redis_manager import redis_manager  # noqa: E402
from deep_agent_server.redis_stream_queue import (  # noqa: E402
    RedisStreamWorkerExecutor,
    _enqueue_run_id,
    _marker_key,
)


class RedisStreamQueueIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await redis_manager.initialize()
        self.client = redis_manager.get_client()
        self.executor = RedisStreamWorkerExecutor()
        await self.client.delete(self.executor._stream_key)
        await self.executor._ensure_consumer_group()

    async def asyncTearDown(self) -> None:
        await self.client.delete(self.executor._stream_key)
        await redis_manager.close()

    async def test_consumer_group_delivery_and_ack(self) -> None:
        run_id = str(uuid4())
        await _enqueue_run_id(run_id)

        self.assertEqual(await self.client.type(self.executor._stream_key), "stream")
        delivery = await self.executor._dequeue_delivery("integration-worker")
        self.assertIsNotNone(delivery)
        assert delivery is not None
        self.assertEqual(delivery.run_id, run_id)

        pending_before = await self.client.xpending(self.executor._stream_key, self.executor._group)
        self.assertEqual(pending_before["pending"], 1)
        self.assertEqual(await self.client.exists(_marker_key(run_id)), 1)

        await self.executor._ack_delivery(delivery)

        pending_after = await self.client.xpending(self.executor._stream_key, self.executor._group)
        self.assertEqual(pending_after["pending"], 0)
        self.assertEqual(await self.client.exists(_marker_key(run_id)), 0)


if __name__ == "__main__":
    unittest.main()
