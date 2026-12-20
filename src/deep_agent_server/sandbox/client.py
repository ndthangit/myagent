"""Length-prefixed JSON client for the sandbox manager."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
from dataclasses import dataclass
from typing import Any

MAX_FRAME_BYTES = 32 * 1024 * 1024


class SandboxManagerError(RuntimeError):
    """The manager rejected a request or could not complete it."""


def _encode_request(token: str, action: str, payload: dict[str, Any]) -> bytes:
    body = json.dumps(
        {"token": token, "action": action, "payload": payload},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        raise SandboxManagerError("sandbox manager request exceeds transport limit")
    return struct.pack("!I", len(body)) + body


def _decode_response(body: bytes) -> dict[str, Any]:
    try:
        response = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SandboxManagerError("sandbox manager returned invalid JSON") from exc
    if not isinstance(response, dict):
        raise SandboxManagerError("sandbox manager returned an invalid response")
    if response.get("ok") is not True:
        raise SandboxManagerError(str(response.get("error", "sandbox manager request failed")))
    result = response.get("result", {})
    if not isinstance(result, dict):
        raise SandboxManagerError("sandbox manager result must be an object")
    return result


@dataclass(frozen=True, slots=True)
class SandboxManagerClient:
    host: str
    port: int
    token: str = ""
    timeout_seconds: int = 10

    def request(self, action: str, payload: dict[str, Any], *, timeout: int | None = None) -> dict[str, Any]:
        effective_timeout = timeout or self.timeout_seconds
        packet = _encode_request(self.token, action, payload)
        try:
            with socket.create_connection((self.host, self.port), timeout=effective_timeout) as connection:
                connection.settimeout(effective_timeout)
                connection.sendall(packet)
                header = _recv_exact(connection, 4)
                size = struct.unpack("!I", header)[0]
                if size > MAX_FRAME_BYTES:
                    raise SandboxManagerError("sandbox manager response exceeds transport limit")
                return _decode_response(_recv_exact(connection, size))
        except (OSError, TimeoutError) as exc:
            raise SandboxManagerError(f"sandbox manager unavailable: {exc}") from exc

    async def arequest(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        effective_timeout = timeout or self.timeout_seconds
        packet = _encode_request(self.token, action, payload)

        async def exchange() -> dict[str, Any]:
            reader, writer = await asyncio.open_connection(self.host, self.port)
            try:
                writer.write(packet)
                await writer.drain()
                size = struct.unpack("!I", await reader.readexactly(4))[0]
                if size > MAX_FRAME_BYTES:
                    raise SandboxManagerError("sandbox manager response exceeds transport limit")
                return _decode_response(await reader.readexactly(size))
            finally:
                writer.close()
                await writer.wait_closed()

        try:
            return await asyncio.wait_for(exchange(), timeout=effective_timeout)
        except SandboxManagerError:
            raise
        except (OSError, TimeoutError, asyncio.IncompleteReadError) as exc:
            raise SandboxManagerError(f"sandbox manager unavailable: {exc}") from exc


def _recv_exact(connection: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = connection.recv(remaining)
        if not chunk:
            raise SandboxManagerError("sandbox manager closed the connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)
