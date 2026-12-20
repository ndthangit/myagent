"""Role-scoped MCP server configuration and tool discovery."""

from __future__ import annotations

import os
import re
from typing import Any

import structlog
from langchain_core.tools import BaseTool

from deep_agent_server.llm_factory import load_llm_config, role_config

logger = structlog.get_logger(__name__)

MCP_SERVER_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?$")


def _role_name(role: str) -> str:
    return role.strip().lower().replace("-", "_")


def _role_env_prefix(role: str) -> str:
    return _role_name(role).upper()


def _string_mapping(value: Any, setting: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    ):
        raise ValueError(f"{setting} must be a TOML table containing string values")
    return dict(value)


def role_mcp_server_names(role: str) -> list[str]:
    """Return the MCP server allowlist assigned only to this role."""
    role_name = _role_name(role)
    env_name = f"{_role_env_prefix(role)}_MCP_SERVERS"
    env_value = os.getenv(env_name)
    configured = role_config(role_name).get("mcp_servers", [])
    if env_value is not None:
        names = [item.strip() for item in env_value.split(",") if item.strip()]
    else:
        if not isinstance(configured, list) or not all(
            isinstance(item, str) for item in configured
        ):
            raise ValueError(f"agents.{role_name}.mcp_servers must be an array of names")
        names = [item.strip() for item in configured if item.strip()]

    names = list(dict.fromkeys(names))
    invalid = [name for name in names if not MCP_SERVER_NAME_PATTERN.fullmatch(name)]
    if invalid:
        raise ValueError(
            f"agents.{role_name}.mcp_servers contains invalid names: {', '.join(invalid)}"
        )
    return names


def role_mcp_failure_mode(role: str) -> str:
    """Choose whether an assigned MCP outage fails or degrades the specialist."""
    role_name = _role_name(role)
    env_name = f"{_role_env_prefix(role)}_MCP_FAILURE_MODE"
    value = os.getenv(env_name) or role_config(role_name).get("mcp_failure_mode", "error")
    if not isinstance(value, str) or value not in {"error", "ignore"}:
        raise ValueError(f"agents.{role_name}.mcp_failure_mode must be error or ignore")
    return value


def _resolve_server(name: str, raw: dict[str, Any]) -> dict[str, Any]:
    if raw.get("enabled", True) is not True:
        raise ValueError(f"MCP server '{name}' is assigned but disabled")

    url = raw.get("url")
    command = raw.get("command")
    if bool(url) == bool(command):
        raise ValueError(f"mcp_servers.{name} must define exactly one of url or command")

    server: dict[str, Any] = {}
    if url:
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError(f"mcp_servers.{name}.url must be an HTTP(S) URL")
        server["url"] = url
        headers = _string_mapping(raw.get("headers"), f"mcp_servers.{name}.headers")
        for header, env_name in _string_mapping(
            raw.get("headers_env"),
            f"mcp_servers.{name}.headers_env",
        ).items():
            value = os.getenv(env_name)
            if not value:
                raise ValueError(
                    f"mcp_servers.{name}.headers_env requires environment variable {env_name}"
                )
            headers[header] = value
        auth_env = raw.get("auth_env")
        if auth_env is not None:
            if not isinstance(auth_env, str) or not auth_env:
                raise ValueError(f"mcp_servers.{name}.auth_env must be an environment variable name")
            token = os.getenv(auth_env)
            if not token:
                raise ValueError(
                    f"mcp_servers.{name}.auth_env requires environment variable {auth_env}"
                )
            headers["Authorization"] = (
                token if token.lower().startswith("bearer ") else f"Bearer {token}"
            )
        if headers:
            server["headers"] = headers
    else:
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"mcp_servers.{name}.command must be a non-empty string")
        server["command"] = command
        args = raw.get("args", [])
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            raise ValueError(f"mcp_servers.{name}.args must be an array of strings")
        if args:
            server["args"] = args
        environment = _string_mapping(raw.get("env"), f"mcp_servers.{name}.env")
        for target_name, source_name in _string_mapping(
            raw.get("env_from"),
            f"mcp_servers.{name}.env_from",
        ).items():
            value = os.getenv(source_name)
            if value is None:
                raise ValueError(
                    f"mcp_servers.{name}.env_from requires environment variable {source_name}"
                )
            environment[target_name] = value
        if environment:
            server["env"] = environment

    return server


def role_mcp_config(role: str) -> dict[str, Any] | None:
    """Build a standard MCPConfig containing only servers allowed for a role."""
    names = role_mcp_server_names(role)
    if not names:
        return None
    catalog = load_llm_config().get("mcp_servers", {})
    missing = [name for name in names if name not in catalog]
    if missing:
        raise ValueError(
            f"agents.{_role_name(role)}.mcp_servers references unknown servers: {', '.join(missing)}"
        )
    return {
        "mcpServers": {
            name: _resolve_server(name, catalog[name])
            for name in names
        }
    }


async def load_role_mcp_tools(role: str) -> list[BaseTool]:
    """Discover only MCP tools assigned to one role; no assignment means no connection."""
    config = role_mcp_config(role)
    if config is None:
        return []
    try:
        # MCP support is an official optional extra of LangChain. Import lazily
        # so roles without MCP do not initialize FastMCP or open connections.
        from langchain.mcp import MCPAdapter

        async with MCPAdapter(config) as adapter:
            tools = await adapter.list_tools(cache_mode="use")
        logger.info(
            "Loaded role-scoped MCP tools",
            agent=role,
            servers=role_mcp_server_names(role),
            tools=[tool.name for tool in tools],
        )
        return list(tools)
    except Exception:
        if role_mcp_failure_mode(role) == "ignore":
            logger.exception(
                "MCP discovery failed; continuing without assigned MCP tools",
                agent=role,
                servers=role_mcp_server_names(role),
            )
            return []
        raise
