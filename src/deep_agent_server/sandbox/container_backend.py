"""Deep Agents sandbox backend backed by a disposable OCI container."""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
from pathlib import Path, PurePosixPath

from deepagents.backends.protocol import ExecuteResponse, FileDownloadResponse, FileUploadResponse
from deepagents.backends.sandbox import BaseSandbox

from deep_agent_server.sandbox.client import SandboxManagerClient, SandboxManagerError
from deep_agent_server.sandbox.config import SandboxSettings


class ContainerSandboxBackend(BaseSandbox):
    """Route filesystem and shell operations to one manager-owned container."""

    enable_capture_offload = True
    workspace_root = "/workspace"
    skills_path = "/workspace/skills/"

    def __init__(
        self,
        *,
        sandbox_id: str,
        client: SandboxManagerClient,
        settings: SandboxSettings,
    ) -> None:
        self._sandbox_id = sandbox_id
        self._client = client
        self._settings = settings
        self._closed = False
        self._initial_files: set[str] = set()

    @classmethod
    async def create(
        cls,
        *,
        client: SandboxManagerClient,
        settings: SandboxSettings,
        task_id: str,
        role: str,
    ) -> "ContainerSandboxBackend":
        result = await client.arequest(
            "create",
            {"task_id": task_id, "role": role, "ttl_seconds": settings.task_timeout_seconds + 30},
            timeout=settings.connect_timeout_seconds + 30,
        )
        sandbox_id = str(result.get("sandbox_id", ""))
        if not sandbox_id:
            raise SandboxManagerError("sandbox manager did not return sandbox_id")
        return cls(sandbox_id=sandbox_id, client=client, settings=settings)

    @property
    def id(self) -> str:
        return self._sandbox_id

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        effective_timeout = timeout or self._settings.command_timeout_seconds
        result = self._client.request(
            "exec",
            {
                "sandbox_id": self.id,
                "command": command,
                "timeout_seconds": effective_timeout,
            },
            timeout=effective_timeout + 15,
        )
        return ExecuteResponse(
            output=str(result.get("output", "")),
            exit_code=_optional_int(result.get("exit_code")),
            truncated=bool(result.get("truncated", False)),
        )

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        effective_timeout = timeout or self._settings.command_timeout_seconds
        result = await self._client.arequest(
            "exec",
            {
                "sandbox_id": self.id,
                "command": command,
                "timeout_seconds": effective_timeout,
            },
            timeout=effective_timeout + 15,
        )
        return ExecuteResponse(
            output=str(result.get("output", "")),
            exit_code=_optional_int(result.get("exit_code")),
            truncated=bool(result.get("truncated", False)),
        )

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses: list[FileUploadResponse] = []
        for path, content in files:
            try:
                self._validate_file_size(content)
                self._client.request(
                    "upload",
                    {
                        "sandbox_id": self.id,
                        "path": path,
                        "content": base64.b64encode(content).decode("ascii"),
                    },
                    timeout=self._settings.connect_timeout_seconds + 30,
                )
                responses.append(FileUploadResponse(path=path))
            except (SandboxManagerError, ValueError) as exc:
                responses.append(FileUploadResponse(path=path, error=str(exc)))
        return responses

    async def aupload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses: list[FileUploadResponse] = []
        for path, content in files:
            try:
                self._validate_file_size(content)
                await self._client.arequest(
                    "upload",
                    {
                        "sandbox_id": self.id,
                        "path": path,
                        "content": base64.b64encode(content).decode("ascii"),
                    },
                    timeout=self._settings.connect_timeout_seconds + 30,
                )
                responses.append(FileUploadResponse(path=path))
            except (SandboxManagerError, ValueError) as exc:
                responses.append(FileUploadResponse(path=path, error=str(exc)))
        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses: list[FileDownloadResponse] = []
        for path in paths:
            try:
                result = self._client.request(
                    "download",
                    {"sandbox_id": self.id, "path": path},
                    timeout=self._settings.connect_timeout_seconds + 30,
                )
                responses.append(
                    FileDownloadResponse(
                        path=path,
                        content=base64.b64decode(str(result["content"]), validate=True),
                    )
                )
            except (SandboxManagerError, ValueError, KeyError) as exc:
                responses.append(FileDownloadResponse(path=path, error=str(exc)))
        return responses

    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses: list[FileDownloadResponse] = []
        for path in paths:
            try:
                result = await self._client.arequest(
                    "download",
                    {"sandbox_id": self.id, "path": path},
                    timeout=self._settings.connect_timeout_seconds + 30,
                )
                responses.append(
                    FileDownloadResponse(
                        path=path,
                        content=base64.b64decode(str(result["content"]), validate=True),
                    )
                )
            except (SandboxManagerError, ValueError, KeyError) as exc:
                responses.append(FileDownloadResponse(path=path, error=str(exc)))
        return responses

    async def push_workspace(self, directory: Path) -> None:
        """Upload a traversal-safe snapshot of a local workspace."""
        root = directory.resolve()
        files: list[tuple[str, bytes]] = []
        total = 0
        initial: set[str] = set()
        for candidate in sorted(root.rglob("*")):
            if candidate.is_symlink():
                raise ValueError(f"workspace contains unsupported symlink: {candidate}")
            if not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if root not in resolved.parents:
                raise ValueError(f"workspace path escaped root: {candidate}")
            relative = candidate.relative_to(root).as_posix()
            content = candidate.read_bytes()
            self._validate_file_size(content)
            total += len(content)
            if total > self._settings.max_workspace_bytes:
                raise ValueError("workspace exceeds SANDBOX_WORKSPACE_MAX_BYTES")
            files.append((f"{self.workspace_root}/{relative}", content))
            if not _is_skill_file(relative):
                initial.add(relative)

        for index in range(0, len(files), 32):
            responses = await self.aupload_files(files[index : index + 32])
            failures = [item for item in responses if item.error]
            if failures:
                raise SandboxManagerError(f"workspace upload failed: {failures[0].error}")
        self._initial_files = initial

    async def pull_workspace(self, directory: Path) -> None:
        """Download regular workspace files and atomically replace each destination."""
        result = await self._client.arequest(
            "list_files",
            {"sandbox_id": self.id, "path": self.workspace_root},
            timeout=self._settings.connect_timeout_seconds + 30,
        )
        raw_paths = result.get("paths", [])
        if not isinstance(raw_paths, list) or not all(isinstance(item, str) for item in raw_paths):
            raise SandboxManagerError("sandbox manager returned an invalid file list")

        relative_paths = {_relative_workspace_path(item) for item in raw_paths}
        relative_paths = {item for item in relative_paths if not _is_skill_file(item)}
        root = directory.resolve()
        total = 0
        for relative in sorted(relative_paths):
            response = (await self.adownload_files([f"{self.workspace_root}/{relative}"]))[0]
            if response.error or response.content is None:
                raise SandboxManagerError(f"workspace download failed for {relative}: {response.error}")
            total += len(response.content)
            if total > self._settings.max_workspace_bytes:
                raise ValueError("exported workspace exceeds SANDBOX_WORKSPACE_MAX_BYTES")
            destination = _safe_local_destination(root, relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary_name = tempfile.mkstemp(prefix=".sandbox-", dir=destination.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(response.content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary_name, destination)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)

        for relative in sorted(self._initial_files - relative_paths):
            destination = _safe_local_destination(root, relative)
            if destination.is_file() and not destination.is_symlink():
                destination.unlink()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._client.arequest(
                "destroy",
                {"sandbox_id": self.id},
                timeout=self._settings.connect_timeout_seconds + 30,
            )
        except SandboxManagerError:
            # The manager TTL/reaper is the final cleanup boundary.
            pass

    def _validate_file_size(self, content: bytes) -> None:
        if len(content) > self._settings.max_file_bytes:
            raise ValueError(f"file exceeds sandbox limit of {self._settings.max_file_bytes} bytes")


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _relative_workspace_path(path: str) -> str:
    pure = PurePosixPath(path)
    root = PurePosixPath("/workspace")
    try:
        relative = pure.relative_to(root)
    except ValueError as exc:
        raise SandboxManagerError(f"sandbox path escaped workspace: {path}") from exc
    if not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise SandboxManagerError(f"invalid sandbox path: {path}")
    return relative.as_posix()


def _safe_local_destination(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError(f"invalid workspace path: {relative}")
    destination = root.joinpath(*pure.parts)
    resolved_parent = destination.parent.resolve()
    if resolved_parent != root and root not in resolved_parent.parents:
        raise ValueError(f"workspace destination escaped root: {relative}")
    return destination


def _is_skill_file(relative: str) -> bool:
    parts = PurePosixPath(relative).parts
    return bool(parts) and parts[0] == "skills"
