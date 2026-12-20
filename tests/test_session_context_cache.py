"""Tests for Redis-cached session conversation context."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage
from redis.exceptions import RedisError

from deep_agent_server.session_context_cache import (
    context_cache_key,
    session_conversation_context,
)


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, *, ex: int) -> None:
        self.values[key] = value
        self.ttls[key] = ex


class BrokenRedis(FakeRedis):
    async def get(self, key: str) -> str | None:
        raise RedisError("offline")


class SessionContextCacheTest(unittest.IsolatedAsyncioTestCase):
    async def test_cache_appends_only_new_conversation_messages(self) -> None:
        redis = FakeRedis()
        first = [HumanMessage(content="Xin chào")]
        resumed = [*first, AIMessage(content="Chào bạn"), HumanMessage(content="Tiếp tục nhé")]

        with (
            patch("deep_agent_server.session_context_cache.redis_manager.get_client", return_value=redis),
            patch.dict(
                "os.environ",
                {
                    "AGENT_SESSION_CONTEXT_CACHE_ENABLED": "true",
                    "AGENT_SESSION_CONTEXT_CACHE_TTL_SECONDS": "3600",
                },
                clear=False,
            ),
        ):
            initial = await session_conversation_context("session-1", first)
            continued = await session_conversation_context("session-1", resumed)

        self.assertEqual(initial, "User: Xin chào")
        self.assertIn("Assistant: Chào bạn", continued)
        self.assertTrue(continued.endswith("User: Tiếp tục nhé"))
        payload = json.loads(redis.values[context_cache_key("session-1")])
        self.assertEqual(payload["message_count"], 3)
        self.assertEqual(redis.ttls[context_cache_key("session-1")], 3600)

    async def test_cache_failure_falls_back_to_checkpoint_messages(self) -> None:
        messages = [HumanMessage(content="State trong PostgreSQL")]
        with (
            patch(
                "deep_agent_server.session_context_cache.redis_manager.get_client",
                return_value=BrokenRedis(),
            ),
            patch.dict(
                "os.environ",
                {"AGENT_SESSION_CONTEXT_CACHE_ENABLED": "true"},
                clear=False,
            ),
        ):
            context = await session_conversation_context("session-2", messages)

        self.assertEqual(context, "User: State trong PostgreSQL")


if __name__ == "__main__":
    unittest.main()
