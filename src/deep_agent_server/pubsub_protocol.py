"""Versioned JSON envelopes exchanged by orchestrator and specialist agents."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator

from deep_agent_server.langfuse_tracing import valid_parent_span_id, valid_trace_id


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def normalize_session_uuid(value: str) -> str:
    """Use an existing UUID or deterministically map an external thread ID to one."""
    try:
        return str(UUID(value))
    except ValueError:
        return str(uuid5(NAMESPACE_URL, f"aegra-session:{value}"))


def agent_thread_uuid(session_uuid: str, agent: str) -> str:
    """Return one stable, isolated logical thread UUID per agent and session."""
    return str(uuid5(UUID(normalize_session_uuid(session_uuid)), f"agent:{agent}"))


class AgentTaskEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[3] = 3
    task_id: str = Field(min_length=1)
    request_id: str = Field(min_length=1)
    session_uuid: str = Field(min_length=1)
    agent_thread_id: str = Field(min_length=1)
    langfuse_trace_id: str = Field(min_length=32, max_length=32)
    langfuse_parent_span_id: str | None = None
    session_objective: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    assistant_id: str = Field(min_length=1)
    agent: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    response_channel: str = Field(min_length=1)
    created_at: str = Field(default_factory=utc_now)

    @field_validator("session_uuid", "agent_thread_id")
    @classmethod
    def valid_uuid(cls, value: str) -> str:
        return str(UUID(value))

    @field_validator("langfuse_trace_id")
    @classmethod
    def valid_langfuse_trace_id(cls, value: str) -> str:
        return valid_trace_id(value)

    @field_validator("langfuse_parent_span_id")
    @classmethod
    def valid_langfuse_parent_span_id(cls, value: str | None) -> str | None:
        return valid_parent_span_id(value)

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_json(cls, payload: str | bytes) -> "AgentTaskEnvelope":
        return cls.model_validate_json(payload)


class AgentResultEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[3] = 3
    task_id: str = Field(min_length=1)
    request_id: str = Field(min_length=1)
    session_uuid: str = Field(min_length=1)
    agent_thread_id: str = Field(min_length=1)
    langfuse_trace_id: str = Field(min_length=32, max_length=32)
    agent: str = Field(min_length=1)
    status: Literal["ok", "error"]
    content: str
    model: str = ""
    worker_id: str = ""
    completed_at: str = Field(default_factory=utc_now)

    @field_validator("session_uuid", "agent_thread_id")
    @classmethod
    def valid_uuid(cls, value: str) -> str:
        return str(UUID(value))

    @field_validator("langfuse_trace_id")
    @classmethod
    def valid_langfuse_trace_id(cls, value: str) -> str:
        return valid_trace_id(value)

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_json(cls, payload: str | bytes) -> "AgentResultEnvelope":
        return cls.model_validate_json(payload)


def compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
