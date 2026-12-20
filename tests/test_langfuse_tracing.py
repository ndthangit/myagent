"""Tests for deterministic session-level Langfuse trace correlation."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from deep_agent_server.langfuse_tracing import (
    langfuse_client,
    observe_agent_operation,
    session_trace_id,
    valid_parent_span_id,
    valid_trace_id,
)


class LangfuseTracingTest(unittest.TestCase):
    def tearDown(self) -> None:
        langfuse_client.cache_clear()

    def test_session_trace_id_is_stable_and_w3c_compatible(self) -> None:
        session_uuid = str(uuid4())
        first = session_trace_id(session_uuid)
        second = session_trace_id(session_uuid)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 32)
        self.assertEqual(valid_trace_id(first), first)
        self.assertNotEqual(first, session_trace_id(str(uuid4())))

    def test_validates_distributed_parent_span_id(self) -> None:
        self.assertEqual(valid_parent_span_id("0123456789abcdef"), "0123456789abcdef")
        self.assertIsNone(valid_parent_span_id(None))
        with self.assertRaisesRegex(ValueError, "16 non-zero"):
            valid_parent_span_id("invalid")

    def test_disabled_tracing_is_transparent_noop(self) -> None:
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}, clear=False):
            langfuse_client.cache_clear()
            with observe_agent_operation(
                name="test",
                trace_id=session_trace_id(str(uuid4())),
                session_uuid=str(uuid4()),
                request_id=str(uuid4()),
                user_id="user",
                assistant_id="agent",
                agent="orchestrator",
            ) as observation:
                self.assertIsNone(observation)


if __name__ == "__main__":
    unittest.main()
