"""Langfuse tracing shared by the orchestrator and distributed workers."""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Iterator

import structlog
from langfuse import Langfuse, get_client, propagate_attributes
from langfuse.langchain import CallbackHandler

from deep_agent_server.usage_metrics import UsageMetricsCallback

logger = structlog.get_logger(__name__)

_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID = re.compile(r"^[0-9a-f]{16}$")


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def tracing_enabled() -> bool:
    """Return whether application-level Langfuse tracing was explicitly enabled."""
    return _truthy(os.getenv("LANGFUSE_TRACING_ENABLED"))


def session_trace_id(session_uuid: str) -> str:
    """Return one deterministic W3C trace ID for the complete chat session."""
    return Langfuse.create_trace_id(seed=f"deep-agent-session:{session_uuid}")


def valid_trace_id(value: str) -> str:
    normalized = value.strip().lower()
    if not _TRACE_ID.fullmatch(normalized) or normalized == "0" * 32:
        raise ValueError("Langfuse trace ID must be 32 non-zero lowercase hex characters")
    return normalized


def valid_parent_span_id(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    if not _SPAN_ID.fullmatch(normalized) or normalized == "0" * 16:
        raise ValueError("Langfuse parent span ID must be 16 non-zero lowercase hex characters")
    return normalized


@lru_cache(maxsize=1)
def langfuse_client() -> Any | None:
    """Create the process-local client, or stay no-op when disabled/misconfigured."""
    if not tracing_enabled():
        return None
    if not os.getenv("LANGFUSE_PUBLIC_KEY") or not os.getenv("LANGFUSE_SECRET_KEY"):
        logger.warning(
            "Langfuse tracing is enabled but credentials are missing; tracing is disabled",
        )
        return None
    return get_client()


def langchain_callbacks() -> list[CallbackHandler]:
    """Create a request-local handler so LangChain calls nest under the active span."""
    if langfuse_client() is None:
        return []
    return [CallbackHandler()]


def langchain_config(
    *,
    run_name: str,
    session_uuid: str,
    request_id: str,
    agent: str,
    model: str,
    configurable: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "run_name": run_name,
        "metadata": {
            "langfuse_session_id": session_uuid,
            "request_id": request_id,
            "agent": agent,
        },
    }
    config["callbacks"] = [*langchain_callbacks(), UsageMetricsCallback(model)]
    if configurable:
        config["configurable"] = configurable
    return config


@contextmanager
def observe_agent_operation(
    *,
    name: str,
    trace_id: str,
    session_uuid: str,
    request_id: str,
    user_id: str,
    assistant_id: str,
    agent: str,
    input: Any = None,
    parent_span_id: str | None = None,
) -> Iterator[Any | None]:
    """Create an observation in the session trace, with a transparent no-op mode."""
    client = langfuse_client()
    if client is None:
        yield None
        return

    trace_context: dict[str, str] = {"trace_id": valid_trace_id(trace_id)}
    parent_id = valid_parent_span_id(parent_span_id)
    if parent_id:
        trace_context["parent_span_id"] = parent_id
    metadata = {
        "request_id": request_id,
        "agent": agent,
        "assistant_id": assistant_id,
    }
    with client.start_as_current_observation(
        as_type="span",
        name=name,
        trace_context=trace_context,
    ) as observation:
        observation.update(input=input, metadata=metadata)
        with propagate_attributes(
            trace_name=f"agent-session:{session_uuid}",
            session_id=session_uuid,
            user_id=user_id,
            tags=["deep-agent", "multi-agent", agent],
            metadata=metadata,
        ):
            yield observation


def update_observation(observation: Any | None, *, output: Any) -> None:
    if observation is not None:
        observation.update(output=output)


def observation_id(observation: Any | None) -> str | None:
    if observation is None:
        return None
    return valid_parent_span_id(str(observation.id))


def flush_langfuse() -> None:
    client = langfuse_client()
    if client is not None:
        client.flush()
