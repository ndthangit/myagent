"""Integration test for correlated specialist fan-out/fan-in over Redis Pub/Sub."""

from __future__ import annotations

import asyncio
import os
import unittest
from uuid import uuid4

from redis.asyncio import Redis

os.environ["REDIS_AGENT_CHANNEL_PREFIX"] = f"test:agents:{uuid4().hex}"
os.environ["SPECIALIST_RESPONSE_TIMEOUT_SECONDS"] = "3"
os.environ["SPECIALIST_SUBSCRIBER_WAIT_SECONDS"] = "1"

from deep_agent_server.pubsub_dispatcher import (  # noqa: E402
    DispatchContext,
    DispatchTask,
    RedisPubSubDispatcher,
    request_channel,
)
from deep_agent_server.pubsub_protocol import (  # noqa: E402
    AgentResultEnvelope,
    AgentTaskEnvelope,
    agent_thread_uuid,
)


class RedisPubSubOrchestrationIntegrationTest(unittest.IsolatedAsyncioTestCase):
    redis_url = "redis://localhost:6379/15"

    async def asyncSetUp(self) -> None:
        self.client = Redis.from_url(self.redis_url, decode_responses=True)
        await self.client.ping()

    async def asyncTearDown(self) -> None:
        prefix = os.environ["REDIS_AGENT_CHANNEL_PREFIX"]
        keys = [key async for key in self.client.scan_iter(f"{prefix}:*")]
        if keys:
            await self.client.delete(*keys)
        await self.client.aclose()

    async def test_dispatches_and_correlates_parallel_results(self) -> None:
        ready = asyncio.Event()
        worker = asyncio.create_task(self._fake_worker(["researcher", "coder"], ready))
        await asyncio.wait_for(ready.wait(), timeout=2)

        request_id = str(uuid4())
        session_uuid = str(uuid4())
        dispatcher = RedisPubSubDispatcher(self.redis_url)
        results = await dispatcher.dispatch(
            [
                DispatchTask(agent="researcher", instruction="Research Redis Pub/Sub semantics"),
                DispatchTask(agent="coder", instruction="Propose an implementation"),
            ],
            DispatchContext(
                request_id=request_id,
                session_uuid=session_uuid,
                session_objective="Design a reliable multi-agent Redis architecture.",
                user_id="user-a",
                assistant_id="agent",
            ),
        )
        await asyncio.wait_for(worker, timeout=2)

        self.assertEqual([item.agent for item in results], ["researcher", "coder"])
        self.assertTrue(all(item.status == "ok" for item in results))
        self.assertTrue(all(item.request_id == request_id for item in results))
        self.assertTrue(all(item.session_uuid == session_uuid for item in results))
        self.assertEqual(len({item.langfuse_trace_id for item in results}), 1)
        self.assertEqual(len({item.agent_thread_id for item in results}), 2)
        self.assertEqual(results[0].agent_thread_id, agent_thread_uuid(session_uuid, "researcher"))
        self.assertEqual(results[1].agent_thread_id, agent_thread_uuid(session_uuid, "coder"))

    async def _fake_worker(self, agents: list[str], ready: asyncio.Event) -> None:
        client = Redis.from_url(self.redis_url, decode_responses=True)
        pubsub = client.pubsub(ignore_subscribe_messages=True)
        await pubsub.subscribe(*(request_channel(agent) for agent in agents))
        ready.set()
        received = 0
        try:
            while received < len(agents):
                message = await pubsub.get_message(timeout=2)
                if not message:
                    continue
                task = AgentTaskEnvelope.from_json(message["data"])
                await client.publish(
                    task.response_channel,
                    AgentResultEnvelope(
                        task_id=task.task_id,
                        request_id=task.request_id,
                        session_uuid=task.session_uuid,
                        agent_thread_id=task.agent_thread_id,
                        langfuse_trace_id=task.langfuse_trace_id,
                        agent=task.agent,
                        status="ok",
                        content=f"completed by {task.agent}",
                        model=f"test:{task.agent}",
                        worker_id="fake-worker",
                    ).to_json(),
                )
                received += 1
        finally:
            await pubsub.aclose()
            await client.aclose()


if __name__ == "__main__":
    unittest.main()
