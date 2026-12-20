"""Minimal Docker/Podman sandbox manager with a narrow authenticated RPC API."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import os
import re
import struct
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import structlog

from deep_agent_server.sandbox.client import MAX_FRAME_BYTES

logger = structlog.get_logger(__name__)

SAFE_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")

EXEC_RUNNER = r"""
import base64, json, os, signal, subprocess, sys, tempfile
timeout = int(sys.argv[1])
limit = int(sys.argv[2])
command = base64.b64decode(sys.argv[3]).decode('utf-8')
timed_out = False
with tempfile.TemporaryFile() as output:
    process = subprocess.Popen(
        command,
        shell=True,
        executable='/bin/sh',
        cwd='/workspace',
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
    output.seek(0)
    raw = output.read(limit + 1)
truncated = len(raw) > limit
raw = raw[:limit]
print(json.dumps({
    'output': base64.b64encode(raw).decode('ascii'),
    'exit_code': 124 if timed_out else process.returncode,
    'truncated': truncated,
    'timed_out': timed_out,
}, separators=(',', ':')))
"""

UPLOAD_RUNNER = r"""
import os, pathlib, sys
target = pathlib.Path(sys.argv[1])
if not target.is_absolute():
    raise SystemExit('path must be absolute')
resolved = target.resolve(strict=False)
roots = [pathlib.Path(item).resolve() for item in ('/workspace', '/tmp', '/large_tool_results')]
if not any(resolved != root and root in resolved.parents for root in roots):
    raise SystemExit('path escaped writable sandbox roots')
resolved.parent.mkdir(parents=True, exist_ok=True)
flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
if hasattr(os, 'O_NOFOLLOW'):
    flags |= os.O_NOFOLLOW
fd = os.open(resolved, flags, 0o600)
with os.fdopen(fd, 'wb') as handle:
    while True:
        chunk = sys.stdin.buffer.read(1024 * 1024)
        if not chunk:
            break
        handle.write(chunk)
"""

DOWNLOAD_RUNNER = r"""
import os, pathlib, stat, sys
target = pathlib.Path(sys.argv[1])
resolved = target.resolve(strict=True)
roots = [pathlib.Path(item).resolve() for item in ('/workspace', '/tmp', '/large_tool_results')]
if not any(root in resolved.parents for root in roots):
    raise SystemExit('path escaped writable sandbox roots')
info = resolved.lstat()
if not stat.S_ISREG(info.st_mode):
    raise SystemExit('path is not a regular file')
limit = int(sys.argv[2])
if info.st_size > limit:
    raise SystemExit('file exceeds download limit')
with resolved.open('rb') as handle:
    while True:
        chunk = handle.read(1024 * 1024)
        if not chunk:
            break
        sys.stdout.buffer.write(chunk)
"""

LIST_RUNNER = r"""
import json, os, pathlib, stat, sys
root = pathlib.Path(sys.argv[1]).resolve(strict=True)
paths = []
violations = []
for current, directories, files in os.walk(root, topdown=True, followlinks=False):
    kept = []
    for name in directories:
        candidate = pathlib.Path(current, name)
        if candidate.is_symlink():
            violations.append(str(candidate))
        else:
            kept.append(name)
    directories[:] = kept
    for name in files:
        candidate = pathlib.Path(current, name)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            violations.append(str(candidate))
            continue
        if stat.S_ISREG(info.st_mode):
            paths.append(str(candidate))
        else:
            violations.append(str(candidate))
print(json.dumps({'paths': sorted(paths), 'violations': sorted(violations)}, separators=(',', ':')))
"""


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


def _float_env(name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True, slots=True)
class ManagerSettings:
    bind: str
    port: int
    token: str
    runtime_binary: str
    namespace: str
    default_image: str
    oci_runtime: str
    memory_mib: int
    cpu_limit: float
    pids_limit: int
    disk_mib: int
    output_max_bytes: int
    max_file_bytes: int
    max_ttl_seconds: int

    @classmethod
    def from_env(cls) -> "ManagerSettings":
        bind = os.getenv("SANDBOX_MANAGER_BIND", "127.0.0.1")
        token = os.getenv("SANDBOX_MANAGER_TOKEN", "")
        if bind not in {"127.0.0.1", "::1", "localhost"} and not token:
            raise ValueError("SANDBOX_MANAGER_TOKEN is required when manager is not loopback-only")
        runtime = os.getenv("SANDBOX_RUNTIME_BINARY", "docker").strip()
        if runtime not in {"docker", "podman"}:
            raise ValueError("SANDBOX_RUNTIME_BINARY must be docker or podman")
        namespace = os.getenv("SANDBOX_MANAGER_NAMESPACE", "default").strip()
        if not SAFE_NAME.fullmatch(namespace):
            raise ValueError("SANDBOX_MANAGER_NAMESPACE contains invalid characters")
        oci_runtime = os.getenv("SANDBOX_OCI_RUNTIME", "runc").strip()
        if not SAFE_NAME.fullmatch(oci_runtime):
            raise ValueError("SANDBOX_OCI_RUNTIME contains invalid characters")
        return cls(
            bind=bind,
            port=_int_env("SANDBOX_MANAGER_PORT", 8090, minimum=1, maximum=65535),
            token=token,
            runtime_binary=runtime,
            namespace=namespace,
            default_image=os.getenv("SANDBOX_IMAGE_DEFAULT", "python:3.12-slim-bookworm"),
            oci_runtime=oci_runtime,
            memory_mib=_int_env("SANDBOX_MEMORY_MIB", 512, minimum=64, maximum=32768),
            cpu_limit=_float_env("SANDBOX_CPU_LIMIT", 1.0, minimum=0.1, maximum=32.0),
            pids_limit=_int_env("SANDBOX_PIDS_LIMIT", 256, minimum=16, maximum=4096),
            disk_mib=_int_env("SANDBOX_DISK_MIB", 2048, minimum=64, maximum=65536),
            output_max_bytes=_int_env(
                "SANDBOX_OUTPUT_MAX_BYTES", 2 * 1024 * 1024, minimum=1024, maximum=16 * 1024 * 1024
            ),
            max_file_bytes=_int_env(
                "SANDBOX_MAX_FILE_BYTES", 16 * 1024 * 1024, minimum=1024, maximum=128 * 1024 * 1024
            ),
            max_ttl_seconds=_int_env("SANDBOX_MAX_TTL_SECONDS", 900, minimum=30, maximum=7200),
        )

    def image_for_role(self, role: str) -> str:
        env_name = f"SANDBOX_IMAGE_{role.upper().replace('-', '_')}"
        return os.getenv(env_name, self.default_image)


@dataclass(slots=True)
class SandboxRecord:
    sandbox_id: str
    task_id: str
    container_name: str
    expires_at: float


class DockerCliRuntime:
    """Strict adapter that never evaluates untrusted data in a host shell."""

    def __init__(self, settings: ManagerSettings) -> None:
        self.settings = settings

    async def check(self) -> None:
        await self._run("info", timeout=20)

    async def cleanup_namespace(self) -> None:
        output = await self._run(
            "ps",
            "-aq",
            "--filter",
            "label=deep-agent-sandbox.managed=true",
            "--filter",
            f"label=deep-agent-sandbox.namespace={self.settings.namespace}",
            timeout=30,
        )
        for container_id in output.decode().splitlines():
            if container_id.strip():
                await self._run("rm", "-f", container_id.strip(), timeout=30, check=False)

    async def create(self, sandbox_id: str, task_id: str, role: str) -> str:
        container_name = f"das-sbx-{self.settings.namespace}-{sandbox_id}"[:128]
        image = self.settings.image_for_role(role)
        args = [
            "run",
            "--detach",
            "--name",
            container_name,
            "--label",
            "deep-agent-sandbox.managed=true",
            "--label",
            f"deep-agent-sandbox.namespace={self.settings.namespace}",
            "--label",
            f"deep-agent-sandbox.task={task_id}",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            str(self.settings.pids_limit),
            "--memory",
            f"{self.settings.memory_mib}m",
            "--memory-swap",
            f"{self.settings.memory_mib}m",
            "--cpus",
            str(self.settings.cpu_limit),
            "--user",
            "65532:65532",
            "--workdir",
            "/workspace",
            "--tmpfs",
            f"/workspace:rw,nosuid,nodev,size={self.settings.disk_mib}m,uid=65532,gid=65532,mode=0700",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=64m,uid=65532,gid=65532,mode=1777",
            "--tmpfs",
            "/large_tool_results:rw,noexec,nosuid,nodev,size=64m,uid=65532,gid=65532,mode=0700",
            "--stop-timeout",
            "1",
            "--init",
        ]
        if self.settings.oci_runtime and self.settings.oci_runtime != "runc":
            args.extend(["--runtime", self.settings.oci_runtime])
        args.extend([image, "sleep", "infinity"])
        try:
            await self._run(*args, timeout=180)
        except BaseException:
            await self.destroy(container_name)
            raise
        return container_name

    async def destroy(self, container_name: str) -> None:
        await self._run("rm", "-f", container_name, timeout=30, check=False)

    async def execute(self, container_name: str, command: str, timeout_seconds: int) -> dict[str, Any]:
        encoded = base64.b64encode(command.encode("utf-8")).decode("ascii")
        raw = await self._exec_python(
            container_name,
            EXEC_RUNNER,
            str(timeout_seconds),
            str(self.settings.output_max_bytes),
            encoded,
            timeout=timeout_seconds + 10,
        )
        try:
            result = json.loads(raw)
            result["output"] = base64.b64decode(result["output"], validate=True).decode(
                "utf-8", errors="replace"
            )
        except (json.JSONDecodeError, KeyError, ValueError, binascii.Error) as exc:
            raise RuntimeError("sandbox exec returned invalid data") from exc
        return result

    async def upload(self, container_name: str, path: str, content: bytes) -> None:
        if len(content) > self.settings.max_file_bytes:
            raise ValueError("file exceeds manager upload limit")
        await self._exec_python(container_name, UPLOAD_RUNNER, path, input_data=content, timeout=60)

    async def download(self, container_name: str, path: str) -> bytes:
        return await self._exec_python(
            container_name,
            DOWNLOAD_RUNNER,
            path,
            str(self.settings.max_file_bytes),
            timeout=60,
        )

    async def list_files(self, container_name: str, path: str) -> list[str]:
        raw = await self._exec_python(container_name, LIST_RUNNER, path, timeout=60)
        try:
            result = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("sandbox file listing returned invalid data") from exc
        violations = result.get("violations", [])
        if violations:
            raise RuntimeError(f"workspace contains unsupported file type: {violations[0]}")
        paths = result.get("paths", [])
        if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
            raise RuntimeError("sandbox file listing returned invalid paths")
        return paths

    async def _exec_python(
        self,
        container_name: str,
        script: str,
        *args: str,
        input_data: bytes | None = None,
        timeout: int,
    ) -> bytes:
        return await self._run(
            "exec",
            "-i",
            "--user",
            "65532:65532",
            "--workdir",
            "/workspace",
            container_name,
            "python",
            "-c",
            script,
            *args,
            input_data=input_data,
            timeout=timeout,
        )

    async def _run(
        self,
        *args: str,
        input_data: bytes | None = None,
        timeout: int,
        check: bool = True,
    ) -> bytes:
        process = await asyncio.create_subprocess_exec(
            self.settings.runtime_binary,
            *args,
            stdin=asyncio.subprocess.PIPE if input_data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(input_data), timeout=timeout)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError(f"{self.settings.runtime_binary} command timed out") from None
        if check and process.returncode != 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(message[:2000] or f"runtime exited with {process.returncode}")
        return stdout


class SandboxManager:
    def __init__(self, settings: ManagerSettings) -> None:
        self.settings = settings
        self.runtime = DockerCliRuntime(settings)
        self.records: dict[str, SandboxRecord] = {}
        self.tasks: dict[str, str] = {}
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        await self.runtime.check()
        await self.runtime.cleanup_namespace()

    async def stop(self) -> None:
        async with self.lock:
            records = list(self.records.values())
            self.records.clear()
            self.tasks.clear()
        await asyncio.gather(
            *(self.runtime.destroy(record.container_name) for record in records),
            return_exceptions=True,
        )

    async def reap(self) -> None:
        while True:
            await asyncio.sleep(5)
            now = time.monotonic()
            async with self.lock:
                expired = [record for record in self.records.values() if record.expires_at <= now]
            for record in expired:
                await self._destroy(record.sandbox_id)

    async def dispatch(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if action == "create":
            return await self._create(payload)
        record = await self._record(payload)
        if action == "destroy":
            await self._destroy(record.sandbox_id)
            return {}
        if action == "exec":
            command = _required_string(payload, "command", maximum=64 * 1024)
            timeout_seconds = _bounded_int(payload, "timeout_seconds", 1, 3600)
            return await self.runtime.execute(record.container_name, command, timeout_seconds)
        if action == "upload":
            path = _sandbox_file_path(payload)
            content = _required_string(payload, "content", maximum=MAX_FRAME_BYTES)
            try:
                decoded = base64.b64decode(content, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("content must be valid base64") from exc
            await self.runtime.upload(record.container_name, path, decoded)
            return {}
        if action == "download":
            content = await self.runtime.download(record.container_name, _sandbox_file_path(payload))
            return {"content": base64.b64encode(content).decode("ascii")}
        if action == "list_files":
            path = _required_string(payload, "path", maximum=256)
            if path != "/workspace":
                raise ValueError("list_files path must be /workspace")
            return {"paths": await self.runtime.list_files(record.container_name, path)}
        raise ValueError(f"unknown action: {action}")

    async def _create(self, payload: dict[str, Any]) -> dict[str, Any]:
        task_id = _required_string(payload, "task_id", maximum=128)
        role = _required_string(payload, "role", maximum=64)
        if not SAFE_NAME.fullmatch(task_id) or not SAFE_NAME.fullmatch(role):
            raise ValueError("task_id or role contains invalid characters")
        ttl = min(_bounded_int(payload, "ttl_seconds", 30, 7200), self.settings.max_ttl_seconds)
        async with self.lock:
            existing_id = self.tasks.get(task_id)
            if existing_id and existing_id in self.records:
                return {"sandbox_id": existing_id}
            sandbox_id = uuid4().hex
            # Keep creation serialized so retries with the same task_id cannot
            # race into two live containers. Container startup is short and the
            # worker already bounds concurrency.
            container_name = await self.runtime.create(sandbox_id, task_id, role)
            record = SandboxRecord(sandbox_id, task_id, container_name, time.monotonic() + ttl)
            self.records[sandbox_id] = record
            self.tasks[task_id] = sandbox_id
        logger.info("Sandbox created", sandbox_id=sandbox_id, task_id=task_id, role=role)
        return {"sandbox_id": sandbox_id}

    async def _record(self, payload: dict[str, Any]) -> SandboxRecord:
        sandbox_id = _required_string(payload, "sandbox_id", maximum=64)
        async with self.lock:
            record = self.records.get(sandbox_id)
        if record is None:
            raise ValueError("unknown sandbox_id")
        if record.expires_at <= time.monotonic():
            await self._destroy(sandbox_id)
            raise ValueError("sandbox expired")
        return record

    async def _destroy(self, sandbox_id: str) -> None:
        async with self.lock:
            record = self.records.pop(sandbox_id, None)
            if record is not None and self.tasks.get(record.task_id) == sandbox_id:
                self.tasks.pop(record.task_id, None)
        if record is not None:
            await self.runtime.destroy(record.container_name)
            logger.info("Sandbox destroyed", sandbox_id=sandbox_id, task_id=record.task_id)


async def _serve_connection(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    manager: SandboxManager,
) -> None:
    try:
        size = struct.unpack("!I", await reader.readexactly(4))[0]
        if size > MAX_FRAME_BYTES:
            raise ValueError("request exceeds transport limit")
        request = json.loads(await reader.readexactly(size))
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
        supplied_token = str(request.get("token", ""))
        if not hmac.compare_digest(supplied_token, manager.settings.token):
            raise PermissionError("unauthorized")
        action = _required_string(request, "action", maximum=64)
        payload = request.get("payload", {})
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        result = await manager.dispatch(action, payload)
        response = {"ok": True, "result": result}
    except (asyncio.IncompleteReadError, json.JSONDecodeError, ValueError, PermissionError, RuntimeError) as exc:
        response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    except Exception:
        logger.exception("Unexpected sandbox manager error")
        response = {"ok": False, "error": "internal sandbox manager error"}
    body = json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        body = b'{"ok":false,"error":"response exceeds transport limit"}'
    writer.write(struct.pack("!I", len(body)) + body)
    await writer.drain()
    writer.close()
    await writer.wait_closed()


def _required_string(payload: dict[str, Any], name: str, *, maximum: int) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError(f"{name} must be a non-empty string up to {maximum} characters")
    return value


def _bounded_int(payload: dict[str, Any], name: str, minimum: int, maximum: int) -> int:
    value = payload.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


def _sandbox_file_path(payload: dict[str, Any]) -> str:
    path = _required_string(payload, "path", maximum=4096)
    allowed = ("/workspace/", "/tmp/", "/large_tool_results/")
    if not path.startswith(allowed) or "\x00" in path:
        raise ValueError("path must be below a writable sandbox root")
    return path


async def main() -> None:
    settings = ManagerSettings.from_env()
    manager = SandboxManager(settings)
    await manager.start()
    server = await asyncio.start_server(
        lambda reader, writer: _serve_connection(reader, writer, manager),
        settings.bind,
        settings.port,
        limit=MAX_FRAME_BYTES + 4,
    )
    reaper = asyncio.create_task(manager.reap())
    addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets or [])
    logger.info("Sandbox manager started", addresses=addresses, runtime=settings.runtime_binary)
    try:
        async with server:
            await server.serve_forever()
    finally:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
        await manager.stop()


if __name__ == "__main__":
    asyncio.run(main())
