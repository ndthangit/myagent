"""Select the specialist backend without exposing runtime access to workers."""

from __future__ import annotations

from pathlib import Path

from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import BackendProtocol

from deep_agent_server.sandbox.client import SandboxManagerClient
from deep_agent_server.sandbox.config import SandboxSettings
from deep_agent_server.sandbox.container_backend import ContainerSandboxBackend


async def create_specialist_backend(
    *,
    role: str,
    task_id: str,
    workspace: Path,
    settings: SandboxSettings | None = None,
) -> BackendProtocol:
    """Create and hydrate the configured backend for one specialist task."""
    selected = settings or SandboxSettings.from_env()
    if not selected.enabled_for(role):
        if selected.required and role.lower() in selected.roles:
            raise RuntimeError(f"container sandbox is required for role '{role}'")
        return FilesystemBackend(root_dir=workspace, virtual_mode=True)

    client = SandboxManagerClient(
        selected.host,
        selected.port,
        selected.token,
        selected.connect_timeout_seconds,
    )
    backend = await ContainerSandboxBackend.create(
        client=client,
        settings=selected,
        task_id=task_id,
        role=role,
    )
    try:
        await backend.push_workspace(workspace)
    except BaseException:
        await backend.aclose()
        raise
    return backend
