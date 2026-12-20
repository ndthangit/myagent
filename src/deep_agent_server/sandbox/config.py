"""Validated configuration for specialist container sandboxes."""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlparse


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _int_env(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True, slots=True)
class SandboxSettings:
    """Application-side settings for selecting and contacting the sandbox."""

    backend: str
    roles: frozenset[str]
    required: bool
    host: str
    port: int
    token: str
    connect_timeout_seconds: int
    command_timeout_seconds: int
    task_timeout_seconds: int
    max_file_bytes: int
    max_workspace_bytes: int

    @classmethod
    def from_env(cls) -> "SandboxSettings":
        backend = os.getenv("AGENT_SANDBOX_BACKEND", "filesystem").strip().lower()
        if backend not in {"filesystem", "container"}:
            raise ValueError("AGENT_SANDBOX_BACKEND must be filesystem or container")

        raw_roles = os.getenv("AGENT_SANDBOX_ROLES", "coder")
        roles = frozenset(item.strip().lower() for item in raw_roles.split(",") if item.strip())
        endpoint = os.getenv("SANDBOX_MANAGER_ENDPOINT", "tcp://127.0.0.1:8090")
        parsed = urlparse(endpoint)
        if parsed.scheme != "tcp" or not parsed.hostname or parsed.port is None:
            raise ValueError("SANDBOX_MANAGER_ENDPOINT must use tcp://host:port")

        return cls(
            backend=backend,
            roles=roles,
            required=_bool_env("AGENT_SANDBOX_REQUIRED", False),
            host=parsed.hostname,
            port=parsed.port,
            token=os.getenv("SANDBOX_MANAGER_TOKEN", ""),
            connect_timeout_seconds=_int_env(
                "SANDBOX_CONNECT_TIMEOUT_SECONDS", 10, minimum=1, maximum=120
            ),
            command_timeout_seconds=_int_env(
                "SANDBOX_COMMAND_TIMEOUT_SECONDS", 120, minimum=1, maximum=3600
            ),
            task_timeout_seconds=_int_env(
                "SANDBOX_TASK_TIMEOUT_SECONDS", 165, minimum=5, maximum=7200
            ),
            max_file_bytes=_int_env(
                "SANDBOX_MAX_FILE_BYTES", 16 * 1024 * 1024, minimum=1024, maximum=128 * 1024 * 1024
            ),
            max_workspace_bytes=_int_env(
                "SANDBOX_WORKSPACE_MAX_BYTES",
                256 * 1024 * 1024,
                minimum=1024,
                maximum=2 * 1024 * 1024 * 1024,
            ),
        )

    def enabled_for(self, role: str) -> bool:
        return self.backend == "container" and role.lower() in self.roles
