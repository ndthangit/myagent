"""Integration test for the Redis Streams SSE transport.

Run Redis first:
    docker compose up -d redis
Then:
    uv run python -m unittest tests.test_redis_stream_broker -v
"""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

os.environ["REDIS_BROKER_ENABLED"] = "true"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ["REDIS_STREAM_PREFIX"] = "test:aegra:sse:"

from aegra_api.core.redis_manager import redis_manager  # noqa: E402
from deep_agent_server.redis_stream_broker import RedisStreamBrokerManager  # noqa: E402


class RedisStreamBrokerIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await redis_manager.initialize()
        self.run_id = str(uuid4())
        self.manager = RedisStreamBrokerManager()
        self.broker = self.manager.get_or_create_broker(self.run_id)

    async def asyncTearDown(self) -> None:
        await redis_manager.get_client().delete(self.broker.stream_key)
        await redis_manager.get_client().delete(f"aegra:run:counter:{self.run_id}")
        await redis_manager.close()

    async def test_stream_type_replay_and_live_read(self) -> None:
        event_1 = f"{self.run_id}_event_1"
        event_2 = f"{self.run_id}_event_2"
        payload_1 = ("messages", {"text": "xin chao"})
        payload_2 = ("end", {"status": "success"})

        await self.broker.put(event_1, payload_1)
        await self.broker.put(event_2, payload_2)

        redis_type = await redis_manager.get_client().type(self.broker.stream_key)
        self.assertEqual(redis_type, "stream")

        replayed = await self.broker.replay(event_1)
        self.assertEqual(replayed, [(event_2, payload_2)])

        received = []
        async for event in self.broker.aiter():
            received.append(event)

        self.assertEqual(received, [(event_1, payload_1), (event_2, payload_2)])


if __name__ == "__main__":
    unittest.main()
