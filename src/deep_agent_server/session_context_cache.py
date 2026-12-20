"""Redis-backed cache for rendered conversation context.

PostgreSQL checkpoints remain the source of truth. This cache only avoids
re-rendering the full append-only message history on every user turn.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Sequence

import structlog
from aegra_api.core.redis_manager import redis_manager
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from redis.exceptions import RedisError

logger = structlog.get_logger(__name__)

_CACHE_VERSION = 1


def _truthy(value: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, default)))
    except (TypeError, ValueError):
        return default


def _content(message: AnyMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content)


def render_messages(messages: Sequence[AnyMessage]) -> str:
    """Render user/assistant messages into the shared specialist context."""
    rows: list[str] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            rows.append(f"User: {_content(message)}")
        elif isinstance(message, AIMessage):
            rows.append(f"Assistant: {_content(message)}")
    return "\n\n".join(rows)


def _bounded(context: str) -> str:
    max_chars = _int_env("AGENT_SESSION_CONTEXT_MAX_CHARS", 20_000, minimum=1_000)
    if len(context) <= max_chars:
        return context
    return "[Earlier session context truncated]\n" + context[-max_chars:]


def _message_marker(message: AnyMessage) -> str:
    payload = {
        "id": getattr(message, "id", None),
        "type": getattr(message, "type", type(message).__name__),
        "content": getattr(message, "content", ""),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def context_cache_key(session_uuid: str) -> str:
    prefix = os.getenv("AGENT_SESSION_CONTEXT_CACHE_PREFIX", "agents:session-context:")
    return f"{prefix}{session_uuid}"


def _full_context(messages: Sequence[AnyMessage]) -> str:
    return _bounded(render_messages(messages))


async def session_conversation_context(
    session_uuid: str,
    messages: Sequence[AnyMessage],
) -> str:
    """Load an append-only cached context, falling back to checkpoint messages."""
    if not _truthy(os.getenv("AGENT_SESSION_CONTEXT_CACHE_ENABLED"), default=True):
        return _full_context(messages)

    key = context_cache_key(session_uuid)
    ttl_seconds = _int_env("AGENT_SESSION_CONTEXT_CACHE_TTL_SECONDS", 604_800)
    client: Any | None = None
    try:
        client = redis_manager.get_client()
        raw = await client.get(key)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        context: str | None = None
        if raw:
            cached = json.loads(raw)
            cached_count = int(cached.get("message_count", -1))
            cached_marker = str(cached.get("last_message_marker", ""))
            if (
                cached.get("version") == _CACHE_VERSION
                and 0 < cached_count <= len(messages)
                and cached_marker == _message_marker(messages[cached_count - 1])
            ):
                context = str(cached.get("context", ""))
                delta = render_messages(messages[cached_count:])
                if delta:
                    context = f"{context}\n\n{delta}" if context else delta
                context = _bounded(context)

        if context is None:
            context = _full_context(messages)

        payload = {
            "version": _CACHE_VERSION,
            "message_count": len(messages),
            "last_message_marker": _message_marker(messages[-1]) if messages else "",
            "context": context,
        }
        await client.set(
            key,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            ex=ttl_seconds,
        )
        return context
    except (RedisError, RuntimeError, ValueError, TypeError, json.JSONDecodeError) as exc:
        logger.warning(
            "Session context cache unavailable; rebuilt from checkpoint state",
            session_uuid=session_uuid,
            error=str(exc),
        )
        return _full_context(messages)

