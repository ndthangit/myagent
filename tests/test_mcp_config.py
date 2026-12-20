"""Tests for role-scoped MCP server selection."""

from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from deep_agent_server.mcp_config import (
    load_role_mcp_tools,
    role_mcp_config,
    role_mcp_failure_mode,
    role_mcp_server_names,
)


CONFIG = """
[defaults]

[mcp_servers.docs]
enabled = true
url = "https://docs.internal/mcp"
auth_env = "DOCS_MCP_TOKEN"
headers_env = { "X-Tenant" = "DOCS_MCP_TENANT" }

[mcp_servers.code]
enabled = true
command = "python"
args = ["-m", "code_mcp"]
env = { LOG_LEVEL = "INFO" }
env_from = { CODE_API_KEY = "CODE_MCP_SECRET" }

[mcp_servers.disabled]
enabled = false
url = "https://disabled.internal/mcp"

[agents.researcher]
mcp_servers = ["docs"]
mcp_failure_mode = "error"

[agents.coder]
mcp_servers = ["code"]
mcp_failure_mode = "ignore"

[agents.writer]
mcp_servers = []
""".strip()


class FakeAdapter:
    last_config: dict | None = None

    def __init__(self, config: dict) -> None:
        FakeAdapter.last_config = config

    async def __aenter__(self) -> "FakeAdapter":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def list_tools(self, *, cache_mode: str) -> list[SimpleNamespace]:
        if cache_mode != "use":
            raise AssertionError("MCP discovery cache mode was not enabled")
        return [SimpleNamespace(name="docs_search")]


class MCPConfigTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.config_path = Path(self.directory.name) / "llm-config.toml"
        self.config_path.write_text(CONFIG, encoding="utf-8")
        self.environment = {
            "LLM_CONFIG_FILE": str(self.config_path),
            "DOCS_MCP_TOKEN": "secret-token",
            "DOCS_MCP_TENANT": "product-team",
            "CODE_MCP_SECRET": "code-secret",
        }

    def tearDown(self) -> None:
        self.directory.cleanup()

    async def test_each_role_receives_only_its_selected_servers(self) -> None:
        with patch.dict(os.environ, self.environment, clear=False):
            researcher = role_mcp_config("researcher")
            coder = role_mcp_config("coder")
            writer = role_mcp_config("writer")

        self.assertEqual(role_mcp_server_names("writer"), [])
        self.assertEqual(list(researcher["mcpServers"]), ["docs"])
        self.assertEqual(list(coder["mcpServers"]), ["code"])
        self.assertEqual(
            researcher["mcpServers"]["docs"]["headers"],
            {"Authorization": "Bearer secret-token", "X-Tenant": "product-team"},
        )
        self.assertEqual(coder["mcpServers"]["code"]["env"]["CODE_API_KEY"], "code-secret")
        self.assertIsNone(writer)

    async def test_loader_skips_adapter_when_role_has_no_mcp(self) -> None:
        with patch.dict(os.environ, self.environment, clear=False):
            tools = await load_role_mcp_tools("writer")
        self.assertEqual(tools, [])

    async def test_loader_discovers_only_selected_role_tools(self) -> None:
        fake_module = types.ModuleType("langchain.mcp")
        fake_module.MCPAdapter = FakeAdapter
        with (
            patch.dict(os.environ, self.environment, clear=False),
            patch.dict(sys.modules, {"langchain.mcp": fake_module}),
        ):
            tools = await load_role_mcp_tools("researcher")

        self.assertEqual([tool.name for tool in tools], ["docs_search"])
        self.assertEqual(list(FakeAdapter.last_config["mcpServers"]), ["docs"])

    async def test_assigned_disabled_server_is_rejected(self) -> None:
        self.config_path.write_text(
            CONFIG + "\n\n[agents.analyst]\nmcp_servers = [\"disabled\"]\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, self.environment, clear=False):
            with self.assertRaisesRegex(ValueError, "assigned but disabled"):
                role_mcp_config("analyst")

    async def test_failure_mode_is_role_specific(self) -> None:
        with patch.dict(os.environ, self.environment, clear=False):
            self.assertEqual(role_mcp_failure_mode("researcher"), "error")
            self.assertEqual(role_mcp_failure_mode("coder"), "ignore")


if __name__ == "__main__":
    unittest.main()
