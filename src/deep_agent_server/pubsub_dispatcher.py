"""Fan-out/fan-in orchestration transport implemented with Redis Pub/Sub."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from deep_agent_server.pubsub_protocol import (
    AgentResultEnvelope,
    AgentTaskEnvelope,
    agent_thread_uuid,
    normalize_session_uuid,
)
from deep_agent_server.langfuse_tracing import session_trace_id

logger = structlog.get_logger(__name__)


def _float_env(name: str, default: float, *, minimum: float = 0.1) -> float:
    try:
        return max(minimum, float(os.getenv(name, default)))
    except ValueError:
        return default


def channel_prefix() -> str:
    return os.getenv("REDIS_AGENT_CHANNEL_PREFIX", "agents")


def request_channel(agent: str) -> str:
    return f"{channel_prefix()}:requests:{agent}"


def response_channel(request_id: str) -> str:
    return f"{channel_prefix()}:responses:{request_id}"


@dataclass(frozen=True, slots=True)
class DispatchTask:
    agent: str
    instruction: str


@dataclass(frozen=True, slots=True)
class DispatchContext:
    request_id: str
    session_uuid: str
    session_objective: str
    user_id: str
    assistant_id: str
    langfuse_trace_id: str = ""
    langfuse_parent_span_id: str | None = None


class RedisPubSubDispatcher:
    """Publish specialist tasks concurrently and collect correlated responses."""

    def __init__(self, redis_url: str | None = None) -> None:
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.response_timeout = _float_env("SPECIALIST_RESPONSE_TIMEOUT_SECONDS", 180.0)
        self.subscriber_wait = _float_env("SPECIALIST_SUBSCRIBER_WAIT_SECONDS", 10.0)

    async def dispatch(
        self,
        tasks: list[DispatchTask],
        context: DispatchContext,
    ) -> list[AgentResultEnvelope]:
        if not tasks:
            return []

        client = Redis.from_url(self.redis_url, decode_responses=True)
        pubsub = client.pubsub(ignore_subscribe_messages=True)
        reply_channel = response_channel(context.request_id)
        session_uuid = normalize_session_uuid(context.session_uuid)
        trace_id = context.langfuse_trace_id or session_trace_id(session_uuid)
        envelopes = [
            AgentTaskEnvelope(
                task_id=str(uuid4()),
                request_id=context.request_id,
                session_uuid=session_uuid,
                agent_thread_id=agent_thread_uuid(session_uuid, task.agent),
                langfuse_trace_id=trace_id,
                langfuse_parent_span_id=context.langfuse_parent_span_id,
                session_objective=context.session_objective,
                user_id=context.user_id,
                assistant_id=context.assistant_id,
                agent=task.agent,
                instruction=task.instruction,
                response_channel=reply_channel,
            )
            for task in tasks
        ]

        try:
            # Subscribe before publishing: Pub/Sub does not retain responses.
            await pubsub.subscribe(reply_channel)
            available = await self._wait_for_subscribers(client, envelopes)
            results: dict[str, AgentResultEnvelope] = {}

            for envelope in envelopes:
                if envelope.agent not in available:
                    results[envelope.task_id] = AgentResultEnvelope(
                        task_id=envelope.task_id,
                        request_id=envelope.request_id,
                        session_uuid=envelope.session_uuid,
                        agent_thread_id=envelope.agent_thread_id,
                        langfuse_trace_id=envelope.langfuse_trace_id,
                        agent=envelope.agent,
                        status="error",
                        content=f"No active subscriber for specialist '{envelope.agent}'.",
                    )
                    continue
                await client.publish(request_channel(envelope.agent), envelope.to_json())

            pending = {item.task_id for item in envelopes} - set(results)
            deadline = monotonic() + self.response_timeout
            while pending and monotonic() < deadline:
                remaining = max(0.1, deadline - monotonic())
                message = await pubsub.get_message(timeout=min(1.0, remaining))
                if not message or message.get("type") != "message":
                    await asyncio.sleep(0)
                    continue
                try:
                    result = AgentResultEnvelope.from_json(message["data"])
                except (ValueError, TypeError):
                    logger.warning("Ignoring invalid specialist response", channel=reply_channel)
                    continue
                if result.request_id == context.request_id and result.task_id in pending:
                    results[result.task_id] = result
                    pending.remove(result.task_id)

            by_id = {item.task_id: item for item in envelopes}
            for task_id in pending:
                envelope = by_id[task_id]
                results[task_id] = AgentResultEnvelope(
                    task_id=task_id,
                    request_id=context.request_id,
                    session_uuid=envelope.session_uuid,
                    agent_thread_id=envelope.agent_thread_id,
                    langfuse_trace_id=envelope.langfuse_trace_id,
                    agent=envelope.agent,
                    status="error",
                    content=f"Specialist '{envelope.agent}' timed out after {self.response_timeout:g}s.",
                )
            return [results[item.task_id] for item in envelopes]
        except RedisError as exc:
            logger.exception("Redis Pub/Sub dispatch failed", request_id=context.request_id)
            return [
                AgentResultEnvelope(
                    task_id=item.task_id,
                    request_id=context.request_id,
                    session_uuid=item.session_uuid,
                    agent_thread_id=item.agent_thread_id,
                    langfuse_trace_id=item.langfuse_trace_id,
                    agent=item.agent,
                    status="error",
                    content=f"Redis Pub/Sub unavailable: {exc}",
                )
                for item in envelopes
            ]
        finally:
            await pubsub.aclose()
            await client.aclose()

    async def _wait_for_subscribers(
        self,
        client: Redis,
        envelopes: list[AgentTaskEnvelope],
    ) -> set[str]:
        agents = list(dict.fromkeys(item.agent for item in envelopes))
        channels = [request_channel(agent) for agent in agents]
        deadline = monotonic() + self.subscriber_wait
        available: set[str] = set()
        while monotonic() < deadline:
            counts = await client.pubsub_numsub(*channels)
            available = {
                agent
                for agent, (_, count) in zip(agents, counts, strict=True)
                if int(count) > 0
            }
            if len(available) == len(agents):
                break
            await asyncio.sleep(0.2)
        return available
