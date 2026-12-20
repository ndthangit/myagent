"""Tests that every Aegra thread resolves to a distinct workspace namespace."""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from tempfile import TemporaryDirectory

from langgraph.runtime import ExecutionInfo, Runtime, ServerInfo

from deep_agent_server.workspace import session_workspace_namespace, specialist_workspace_path


@dataclass
class User:
    identity: str


def runtime_for(thread_id: str, *, user_id: str = "user-1") -> Runtime[None]:
    return Runtime(
        execution_info=ExecutionInfo(
            checkpoint_id="checkpoint",
            checkpoint_ns="",
            task_id="task",
            thread_id=thread_id,
            run_id="run",
        ),
        server_info=ServerInfo(
            assistant_id="agent",
            graph_id="agent",
            user=User(user_id),
        ),
    )


class WorkspaceIsolationTest(unittest.TestCase):
    def test_threads_have_distinct_namespaces(self) -> None:
        first = session_workspace_namespace(runtime_for("thread-a"))
        second = session_workspace_namespace(runtime_for("thread-b"))

        self.assertEqual(first, ("agent-workspaces", "user-1", "agent", "thread-a"))
        self.assertEqual(second, ("agent-workspaces", "user-1", "agent", "thread-b"))
        self.assertNotEqual(first, second)

    def test_thread_is_required(self) -> None:
        runtime = Runtime(
            server_info=ServerInfo(
                assistant_id="agent",
                graph_id="agent",
                user=User("user-1"),
            )
        )
        with self.assertRaisesRegex(RuntimeError, "thread_id"):
            session_workspace_namespace(runtime)

    def test_specialist_workspaces_are_isolated_by_thread_and_agent(self) -> None:
        with TemporaryDirectory() as root:
            research_a = specialist_workspace_path(
                root,
                user_id="user-1",
                assistant_id="agent",
                thread_id="thread-a",
                agent="researcher",
            )
            research_b = specialist_workspace_path(
                root,
                user_id="user-1",
                assistant_id="agent",
                thread_id="thread-b",
                agent="researcher",
            )
            coder_a = specialist_workspace_path(
                root,
                user_id="user-1",
                assistant_id="agent",
                thread_id="thread-a",
                agent="coder",
            )

            self.assertTrue(research_a.is_dir())
            self.assertEqual(len({research_a, research_b, coder_a}), 3)
            self.assertEqual(research_a.name, "researcher")


if __name__ == "__main__":
    unittest.main()
