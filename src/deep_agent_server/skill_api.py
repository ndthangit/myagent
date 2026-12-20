"""Administrative HTTP API for creating and assigning Agent Skills."""

from __future__ import annotations

import os
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field

from deep_agent_server.agent_registry import AGENT_ROLES
from deep_agent_server.skill_manager import SkillManager, SkillRecord

router = APIRouter(prefix="/admin/skills", tags=["skills"])
manager = SkillManager()


class SkillCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = Field(min_length=3, max_length=1_024)
    instructions: str = Field(min_length=1, max_length=262_144)
    resources: dict[str, str] = Field(default_factory=dict)
    assigned_agents: list[str] = Field(default_factory=list)
    enabled: bool = True


class SkillUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, min_length=3, max_length=1_024)
    instructions: str | None = Field(default=None, min_length=1, max_length=262_144)
    resources: dict[str, str] | None = None
    assigned_agents: list[str] | None = None
    enabled: bool | None = None


def require_skill_admin(
    token: Annotated[str | None, Header(alias="X-Skill-Admin-Token")] = None,
) -> None:
    expected = os.getenv("SKILL_ADMIN_TOKEN", "")
    if expected and (token is None or not secrets.compare_digest(token, expected)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid skill admin token")


Admin = Annotated[None, Depends(require_skill_admin)]


def _not_found(name: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"skill '{name}' not found")


@router.get("", response_model=list[SkillRecord])
def list_skills(_: Admin) -> list[SkillRecord]:
    return manager.list()


@router.get("/{name}", response_model=SkillRecord)
def get_skill(name: str, _: Admin) -> SkillRecord:
    try:
        return manager.get(name)
    except KeyError as exc:
        raise _not_found(name) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("", response_model=SkillRecord, status_code=status.HTTP_201_CREATED)
def create_skill(payload: SkillCreate, _: Admin) -> SkillRecord:
    try:
        return manager.create(**payload.model_dump())
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=f"skill '{payload.name}' already exists") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/{name}", response_model=SkillRecord)
def update_skill(name: str, payload: SkillUpdate, _: Admin) -> SkillRecord:
    try:
        return manager.update(name, **payload.model_dump(exclude_unset=True))
    except KeyError as exc:
        raise _not_found(name) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_skill(name: str, _: Admin) -> Response:
    try:
        manager.delete(name)
    except KeyError as exc:
        raise _not_found(name) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/{name}/agents/{agent}", response_model=SkillRecord)
def attach_skill(name: str, agent: str, _: Admin) -> SkillRecord:
    if agent not in AGENT_ROLES:
        raise HTTPException(status_code=422, detail=f"unknown agent role: {agent}")
    try:
        return manager.attach(name, agent)
    except KeyError as exc:
        raise _not_found(name) from exc


@router.delete("/{name}/agents/{agent}", response_model=SkillRecord)
def detach_skill(name: str, agent: str, _: Admin) -> SkillRecord:
    if agent not in AGENT_ROLES:
        raise HTTPException(status_code=422, detail=f"unknown agent role: {agent}")
    try:
        return manager.detach(name, agent)
    except KeyError as exc:
        raise _not_found(name) from exc


@router.get("/agents/{agent}/assigned", response_model=list[SkillRecord])
def skills_for_agent(agent: str, _: Admin) -> list[SkillRecord]:
    try:
        return manager.for_agent(agent)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
