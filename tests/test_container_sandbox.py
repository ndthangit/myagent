"""Contract tests for the container sandbox without requiring a Docker daemon."""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deep_agent_server.sandbox.config import SandboxSettings
from deep_agent_server.sandbox.client import SandboxManagerClient, SandboxManagerError
from deep_agent_server.sandbox.container_backend import ContainerSandboxBackend
from deep_agent_server.sandbox_manager import (
    DockerCliRuntime,
    ManagerSettings,
    SandboxManager,
    _serve_connection,
)


def settings() -> SandboxSettings:
    return SandboxSettings(
        backend="container",
        roles=frozenset({"coder"}),
        required=True,
        host="127.0.0.1",
        port=8090,
        token="test",
        connect_timeout_seconds=2,
        command_timeout_seconds=5,
        task_timeout_seconds=10,
        max_file_bytes=1024 * 1024,
        max_workspace_bytes=4 * 1024 * 1024,
    )


class MemoryManagerClient:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.destroyed = False

    async def arequest(self, action: str, payload: dict, *, timeout: int | None = None) -> dict:
        del timeout
        if action == "create":
            return {"sandbox_id": "sandbox-1"}
        if action == "upload":
            self.files[payload["path"]] = base64.b64decode(payload["content"])
            return {}
        if action == "download":
            return {"content": base64.b64encode(self.files[payload["path"]]).decode()}
        if action == "list_files":
            return {"paths": sorted(self.files)}
        if action == "exec":
            return {"output": "ok", "exit_code": 0, "truncated": False}
        if action == "destroy":
            self.destroyed = True
            return {}
        raise AssertionError(action)

    def request(self, action: str, payload: dict, *, timeout: int | None = None) -> dict:
        del timeout
        if action == "exec":
            return {"output": payload["command"], "exit_code": 0, "truncated": False}
        raise AssertionError(action)


class SandboxSettingsTests(unittest.TestCase):
    def test_parses_container_endpoint_and_roles(self) -> None:
        environment = {
            "AGENT_SANDBOX_BACKEND": "container",
            "AGENT_SANDBOX_ROLES": "coder,researcher",
            "SANDBOX_MANAGER_ENDPOINT": "tcp://sandbox.local:9000",
            "SANDBOX_MANAGER_TOKEN": "secret",
        }
        with patch.dict(os.environ, environment, clear=True):
            value = SandboxSettings.from_env()
        self.assertTrue(value.enabled_for("coder"))
        self.assertEqual(value.host, "sandbox.local")
        self.assertEqual(value.port, 9000)

    def test_rejects_http_endpoint(self) -> None:
        with patch.dict(
            os.environ,
            {"SANDBOX_MANAGER_ENDPOINT": "http://localhost:8090"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "tcp://"):
                SandboxSettings.from_env()


class ContainerBackendTests(unittest.IsolatedAsyncioTestCase):
    async def test_workspace_round_trip_and_cleanup(self) -> None:
        client = MemoryManagerClient()
        backend = await ContainerSandboxBackend.create(
            client=client,  # type: ignore[arg-type]
            settings=settings(),
            task_id="task-1",
            role="coder",
        )
        with tempfile.TemporaryDirectory() as root_name:
            root = Path(root_name)
            (root / "old.txt").write_text("old", encoding="utf-8")
            (root / "skills").mkdir()
            (root / "skills" / "SKILL.md").write_text("trusted", encoding="utf-8")
            await backend.push_workspace(root)

            client.files.pop("/workspace/old.txt")
            client.files["/workspace/new.txt"] = b"new"
            client.files["/workspace/skills/SKILL.md"] = b"untrusted change"
            await backend.pull_workspace(root)

            self.assertFalse((root / "old.txt").exists())
            self.assertEqual((root / "new.txt").read_text(encoding="utf-8"), "new")
            self.assertEqual(
                (root / "skills" / "SKILL.md").read_text(encoding="utf-8"),
                "trusted",
            )

        await backend.aclose()
        await backend.aclose()
        self.assertTrue(client.destroyed)

    async def test_async_execute_maps_manager_response(self) -> None:
        backend = ContainerSandboxBackend(
            sandbox_id="sandbox-1",
            client=MemoryManagerClient(),  # type: ignore[arg-type]
            settings=settings(),
        )
        response = await backend.aexecute("printf ok")
        self.assertEqual(response.output, "ok")
        self.assertEqual(response.exit_code, 0)


class RecordingRuntime(DockerCliRuntime):
    def __init__(self, value: ManagerSettings) -> None:
        super().__init__(value)
        self.calls: list[tuple[str, ...]] = []

    async def _run(  # type: ignore[override]
        self,
        *args: str,
        input_data: bytes | None = None,
        timeout: int,
        check: bool = True,
    ) -> bytes:
        del input_data, timeout, check
        self.calls.append(args)
        return b"container-id\n"


class DockerRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_applies_security_and_resource_options(self) -> None:
        value = ManagerSettings(
            bind="127.0.0.1",
            port=8090,
            token="",
            runtime_binary="docker",
            namespace="test",
            default_image="python:3.12-slim-bookworm",
            oci_runtime="runc",
            memory_mib=512,
            cpu_limit=1.0,
            pids_limit=256,
            disk_mib=2048,
            output_max_bytes=1024,
            max_file_bytes=1024,
            max_ttl_seconds=900,
        )
        runtime = RecordingRuntime(value)
        await runtime.create("abc", "task-1", "coder")
        args = runtime.calls[0]
        rendered = " ".join(args)
        self.assertIn("--network none", rendered)
        self.assertIn("--read-only", args)
        self.assertIn("--cap-drop ALL", rendered)
        self.assertIn("no-new-privileges:true", args)
        self.assertIn("--pids-limit 256", rendered)
        self.assertIn("--memory 512m", rendered)
        self.assertIn("--user 65532:65532", rendered)
        self.assertNotIn("--privileged", args)


class FakeRuntime:
    def __init__(self) -> None:
        self.destroyed: list[str] = []

    async def create(self, sandbox_id: str, task_id: str, role: str) -> str:
        del task_id, role
        return f"container-{sandbox_id}"

    async def destroy(self, container_name: str) -> None:
        self.destroyed.append(container_name)

    async def execute(self, container_name: str, command: str, timeout_seconds: int) -> dict:
        del container_name, timeout_seconds
        return {"output": command, "exit_code": 0, "truncated": False}


class ManagerProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        value = ManagerSettings(
            bind="127.0.0.1",
            port=0,
            token="shared-secret",
            runtime_binary="docker",
            namespace="test",
            default_image="python:3.12-slim-bookworm",
            oci_runtime="runc",
            memory_mib=512,
            cpu_limit=1.0,
            pids_limit=256,
            disk_mib=2048,
            output_max_bytes=1024,
            max_file_bytes=1024,
            max_ttl_seconds=900,
        )
        self.manager = SandboxManager(value)
        self.runtime = FakeRuntime()
        self.manager.runtime = self.runtime  # type: ignore[assignment]
        self.server = await asyncio.start_server(
            lambda reader, writer: _serve_connection(reader, writer, self.manager),
            "127.0.0.1",
            0,
        )
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        await self.manager.stop()

    async def test_create_exec_destroy_over_authenticated_protocol(self) -> None:
        client = SandboxManagerClient("127.0.0.1", self.port, "shared-secret", 2)
        created = await client.arequest(
            "create",
            {"task_id": "task-1", "role": "coder", "ttl_seconds": 60},
        )
        sandbox_id = created["sandbox_id"]
        executed = await client.arequest(
            "exec",
            {"sandbox_id": sandbox_id, "command": "printf ok", "timeout_seconds": 5},
        )
        self.assertEqual(executed["output"], "printf ok")
        await client.arequest("destroy", {"sandbox_id": sandbox_id})
        self.assertTrue(self.runtime.destroyed)

    async def test_rejects_wrong_token(self) -> None:
        client = SandboxManagerClient("127.0.0.1", self.port, "wrong", 2)
        with self.assertRaisesRegex(SandboxManagerError, "unauthorized"):
            await client.arequest(
                "create",
                {"task_id": "task-1", "role": "coder", "ttl_seconds": 60},
            )


if __name__ == "__main__":
    unittest.main()
