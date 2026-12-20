"""Run a destructive-only-to-its-own-task smoke test against sandbox-manager."""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

from deep_agent_server.sandbox.client import SandboxManagerClient
from deep_agent_server.sandbox.config import SandboxSettings
from deep_agent_server.sandbox.container_backend import ContainerSandboxBackend


async def run(endpoint: str, token: str) -> None:
    parsed = urlparse(endpoint)
    if parsed.scheme != "tcp" or not parsed.hostname or parsed.port is None:
        raise ValueError("endpoint must use tcp://host:port")
    settings = SandboxSettings(
        backend="container",
        roles=frozenset({"coder"}),
        required=True,
        host=parsed.hostname,
        port=parsed.port,
        token=token,
        connect_timeout_seconds=10,
        command_timeout_seconds=30,
        task_timeout_seconds=90,
        max_file_bytes=16 * 1024 * 1024,
        max_workspace_bytes=64 * 1024 * 1024,
    )
    client = SandboxManagerClient(parsed.hostname, parsed.port, token, 10)
    backend = await ContainerSandboxBackend.create(
        client=client,
        settings=settings,
        task_id=f"smoke-{uuid4().hex}",
        role="coder",
    )
    try:
        with tempfile.TemporaryDirectory() as directory_name:
            directory = Path(directory_name)
            (directory / "input.txt").write_text("sandbox", encoding="utf-8")
            await backend.push_workspace(directory)

            result = await backend.aexecute(
                "python -c \"from pathlib import Path; "
                "p=Path('/workspace/input.txt'); "
                "Path('/workspace/output.txt').write_text(p.read_text().upper())\" "
                "&& test \"$(ls /sys/class/net)\" = lo "
                "&& test -z \"$OPENAI_API_KEY\""
            )
            if result.exit_code != 0:
                raise RuntimeError(f"sandbox command failed: {result.output}")
            await backend.pull_workspace(directory)
            output = (directory / "output.txt").read_text(encoding="utf-8")
            if output != "SANDBOX":
                raise RuntimeError(f"unexpected workspace output: {output!r}")
            print(f"sandbox smoke test passed (sandbox_id={backend.id})")
    finally:
        await backend.aclose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:8090")
    parser.add_argument("--token", required=True)
    arguments = parser.parse_args()
    asyncio.run(run(arguments.endpoint, arguments.token))


if __name__ == "__main__":
    main()
