"""Read-only API for aggregate LLM usage statistics."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from redis.exceptions import RedisError

from deep_agent_server.usage_metrics import UsageMetricsStore

router = APIRouter(prefix="/admin/usage", tags=["usage"])
store = UsageMetricsStore()


class ModelUsageResponse(BaseModel):
    model: str
    requests: int
    input_tokens: int
    output_tokens: int


class UsageResponse(BaseModel):
    requests: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    models: list[ModelUsageResponse]
    started_at: str | None
    updated_at: str | None


@router.get("", response_model=UsageResponse)
async def usage_summary() -> UsageResponse:
    try:
        snapshot = await store.snapshot()
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="usage metrics store is unavailable",
        ) from exc
    return UsageResponse(
        requests=snapshot.requests,
        input_tokens=snapshot.input_tokens,
        output_tokens=snapshot.output_tokens,
        total_tokens=snapshot.input_tokens + snapshot.output_tokens,
        models=[ModelUsageResponse(**vars(item)) for item in snapshot.models],
        started_at=snapshot.started_at,
        updated_at=snapshot.updated_at,
    )
