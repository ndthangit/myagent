"""Durable, thread-isolated workspace for Deep Agents."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from deepagents.backends import StoreBackend
from langgraph.runtime import Runtime


def session_workspace_namespace(runtime: Runtime[Any]) -> tuple[str, ...]:
    """Scope files by authenticated user, assistant, and Aegra thread."""
    execution_info = runtime.execution_info
    thread_id = execution_info.thread_id if execution_info else None
    if not thread_id:
        raise RuntimeError("Deep Agent workspace requires a stateful Aegra thread_id")

    server_info = runtime.server_info
    assistant_id = server_info.assistant_id if server_info else "agent"
    user = server_info.user if server_info else None
    user_id = str(user.identity) if user is not None else "anonymous"
    prefix = os.getenv("AGENT_WORKSPACE_PREFIX", "agent-workspaces")
    return (prefix, user_id, assistant_id, thread_id)


workspace_backend = StoreBackend(namespace=session_workspace_namespace)


@dataclass(frozen=True, slots=True)
class SessionIdentity:
    thread_id: str
    user_id: str
    assistant_id: str


def session_identity(runtime: Runtime[Any]) -> SessionIdentity:
    """Read the current Aegra identity without exposing server objects to messages."""
    execution_info = runtime.execution_info
    thread_id = execution_info.thread_id if execution_info else None
    if not thread_id:
        raise RuntimeError("Orchestration requires a stateful Aegra thread_id")

    server_info = runtime.server_info
    assistant_id = server_info.assistant_id if server_info else "agent"
    user = server_info.user if server_info else None
    user_id = str(user.identity) if user is not None else "anonymous"
    return SessionIdentity(str(thread_id), user_id, str(assistant_id))


def specialist_workspace_path(
    root: str | Path,
    *,
    user_id: str,
    assistant_id: str,
    thread_id: str,
    agent: str,
) -> Path:
    """Return a traversal-safe workspace unique to one specialist and session."""

    def opaque(value: str) -> str:
        return sha256(value.encode("utf-8")).hexdigest()[:24]

    safe_agent = re.sub(r"[^a-zA-Z0-9_-]", "_", agent)[:64] or "agent"
    root_path = Path(root).resolve()
    workspace = root_path / opaque(user_id) / opaque(assistant_id) / opaque(thread_id) / safe_agent
    workspace.mkdir(parents=True, exist_ok=True)
    resolved = workspace.resolve()
    if root_path not in resolved.parents:
        raise RuntimeError("Specialist workspace escaped its configured root")
    return resolved

