"""Collect aggregate LLM request and token usage across distributed workers."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import structlog
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult
from redis.asyncio import Redis

logger = structlog.get_logger(__name__)


def _redis_prefix() -> str:
    return os.getenv("USAGE_METRICS_REDIS_PREFIX", "deep-agent:usage").rstrip(":")


def _integer(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _first_generation(result: LLMResult) -> Any | None:
    if not result.generations or not result.generations[0]:
        return None
    return result.generations[0][0]


def token_usage(result: LLMResult) -> tuple[int, int]:
    """Read normalized usage metadata with provider-specific fallbacks."""
    generation = _first_generation(result)
    message = getattr(generation, "message", None)
    usage = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict):
        return _integer(usage.get("input_tokens")), _integer(usage.get("output_tokens"))

    response_metadata = getattr(message, "response_metadata", None)
    if isinstance(response_metadata, dict):
        provider_usage = response_metadata.get("token_usage") or response_metadata.get("usage")
        if isinstance(provider_usage, dict):
            return (
                _integer(provider_usage.get("prompt_tokens", provider_usage.get("input_tokens"))),
                _integer(
                    provider_usage.get("completion_tokens", provider_usage.get("output_tokens"))
                ),
            )

    llm_output = result.llm_output or {}
    provider_usage = llm_output.get("token_usage") or llm_output.get("usage")
    if isinstance(provider_usage, dict):
        return (
            _integer(provider_usage.get("prompt_tokens", provider_usage.get("input_tokens"))),
            _integer(provider_usage.get("completion_tokens", provider_usage.get("output_tokens"))),
        )
    return 0, 0


def result_model(result: LLMResult) -> str:
    """Best-effort provider model name for callbacks without a configured fallback."""
    generation = _first_generation(result)
    message = getattr(generation, "message", None)
    response_metadata = getattr(message, "response_metadata", None)
    if isinstance(response_metadata, dict):
        model = response_metadata.get("model_name") or response_metadata.get("model")
        if model:
            return str(model)
    llm_output = result.llm_output or {}
    model = llm_output.get("model_name") or llm_output.get("model")
    return str(model) if model else "unknown"


@dataclass(frozen=True)
class ModelUsage:
    model: str
    requests: int
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class UsageSnapshot:
    requests: int
    input_tokens: int
    output_tokens: int
    models: list[ModelUsage]
    started_at: str | None
    updated_at: str | None


class UsageMetricsStore:
    """Redis-backed counters shared by API, graph workers, and specialist workers."""

    def __init__(self, redis_url: str | None = None, prefix: str | None = None) -> None:
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.prefix = (prefix or _redis_prefix()).rstrip(":")

    def _key(self, name: str) -> str:
        return f"{self.prefix}:{name}"

    async def record(self, model: str, input_tokens: int, output_tokens: int) -> None:
        now = int(time.time())
        client = Redis.from_url(self.redis_url, decode_responses=True)
        try:
            async with client.pipeline(transaction=True) as pipeline:
                pipeline.hincrby(self._key("totals"), "requests", 1)
                pipeline.hincrby(self._key("totals"), "input_tokens", input_tokens)
                pipeline.hincrby(self._key("totals"), "output_tokens", output_tokens)
                pipeline.hincrby(self._key("model_requests"), model, 1)
                pipeline.hincrby(self._key("model_input_tokens"), model, input_tokens)
                pipeline.hincrby(self._key("model_output_tokens"), model, output_tokens)
                pipeline.hsetnx(self._key("meta"), "started_at", now)
                pipeline.hset(self._key("meta"), "updated_at", now)
                await pipeline.execute()
        finally:
            await client.aclose()

    async def snapshot(self) -> UsageSnapshot:
        client = Redis.from_url(self.redis_url, decode_responses=True)
        try:
            async with client.pipeline(transaction=False) as pipeline:
                pipeline.hgetall(self._key("totals"))
                pipeline.hgetall(self._key("model_requests"))
                pipeline.hgetall(self._key("model_input_tokens"))
                pipeline.hgetall(self._key("model_output_tokens"))
                pipeline.hgetall(self._key("meta"))
                totals, requests, inputs, outputs, meta = await pipeline.execute()
        finally:
            await client.aclose()

        model_names = set(requests) | set(inputs) | set(outputs)
        models = sorted(
            (
                ModelUsage(
                    model=model,
                    requests=_integer(requests.get(model)),
                    input_tokens=_integer(inputs.get(model)),
                    output_tokens=_integer(outputs.get(model)),
                )
                for model in model_names
            ),
            key=lambda item: (-item.requests, item.model.lower()),
        )
        return UsageSnapshot(
            requests=_integer(totals.get("requests")),
            input_tokens=_integer(totals.get("input_tokens")),
            output_tokens=_integer(totals.get("output_tokens")),
            models=models,
            started_at=_iso_timestamp(meta.get("started_at")),
            updated_at=_iso_timestamp(meta.get("updated_at")),
        )


def _iso_timestamp(value: Any) -> str | None:
    timestamp = _integer(value)
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


class UsageMetricsCallback(AsyncCallbackHandler):
    """Record one successful provider request whenever an LLM run completes."""

    def __init__(self, model: str, store: UsageMetricsStore | None = None) -> None:
        self.model = model
        self.store = store or UsageMetricsStore()

    async def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        input_tokens, output_tokens = token_usage(response)
        model = self.model or result_model(response)
        try:
            await self.store.record(model, input_tokens, output_tokens)
        except Exception as exc:
            # Metrics must never turn an otherwise successful model call into a failed run.
            logger.warning("Unable to record LLM usage metrics", model=model, error=repr(exc))

