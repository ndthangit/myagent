"""Tests for shared session UUIDs and isolated deterministic agent threads."""

from __future__ import annotations

import unittest
from uuid import UUID, uuid4

from deep_agent_server.pubsub_protocol import agent_thread_uuid, normalize_session_uuid


class SessionThreadTest(unittest.TestCase):
    def test_each_agent_has_a_distinct_stable_thread_in_one_session(self) -> None:
        session_uuid = str(uuid4())
        researcher = agent_thread_uuid(session_uuid, "researcher")
        coder = agent_thread_uuid(session_uuid, "coder")

        self.assertNotEqual(researcher, coder)
        self.assertEqual(researcher, agent_thread_uuid(session_uuid, "researcher"))
        self.assertEqual(UUID(researcher).version, 5)
        self.assertEqual(UUID(coder).version, 5)

    def test_non_uuid_server_thread_maps_to_stable_session_uuid(self) -> None:
        first = normalize_session_uuid("legacy-thread-id")
        second = normalize_session_uuid("legacy-thread-id")

        self.assertEqual(first, second)
        self.assertEqual(UUID(first).version, 5)


if __name__ == "__main__":
    unittest.main()
