"""Persistent Agent Skills catalog and specialist assignments."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

import structlog
from pydantic import BaseModel, ConfigDict, Field, field_validator

from deep_agent_server.agent_registry import AGENT_ROLES
from deep_agent_server.llm_factory import get_role_skills, get_role_skills_mode

logger = structlog.get_logger(__name__)

SKILL_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
RESOURCE_ROOTS = {"references", "scripts", "assets"}
MAX_RESOURCE_FILES = 100
MAX_SKILL_BYTES = 1_048_576


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class SkillRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = Field(min_length=3, max_length=1_024)
    instructions: str = Field(min_length=1, max_length=262_144)
    resources: dict[str, str] = Field(default_factory=dict)
    assigned_agents: list[str] = Field(default_factory=list)
    enabled: bool = True
    version: int = Field(default=1, ge=1)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not SKILL_NAME_PATTERN.fullmatch(value):
            raise ValueError("skill name must use lowercase letters, digits, and hyphens")
        return value

    @field_validator("assigned_agents")
    @classmethod
    def valid_agents(cls, values: list[str]) -> list[str]:
        unique = list(dict.fromkeys(values))
        unknown = sorted(set(unique) - set(AGENT_ROLES))
        if unknown:
            raise ValueError(f"unknown agent roles: {', '.join(unknown)}")
        return unique

    @field_validator("resources")
    @classmethod
    def valid_resources(cls, values: dict[str, str]) -> dict[str, str]:
        if len(values) > MAX_RESOURCE_FILES:
            raise ValueError(f"a skill may contain at most {MAX_RESOURCE_FILES} resource files")
        total = 0
        for raw_path, content in values.items():
            path = PurePosixPath(raw_path)
            if (
                path.is_absolute()
                or ".." in path.parts
                or len(path.parts) < 2
                or path.parts[0] not in RESOURCE_ROOTS
                or any(part.startswith(".") for part in path.parts)
            ):
                raise ValueError(
                    f"invalid resource path '{raw_path}'; use references/, scripts/, or assets/"
                )
            total += len(content.encode("utf-8"))
        if total > MAX_SKILL_BYTES:
            raise ValueError(f"skill resources exceed {MAX_SKILL_BYTES} bytes")
        return values


class SkillManager:
    """Manage skill folders and materialize agent-specific skill sources."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or os.getenv("AGENT_SKILL_ROOT", "./.agent-skills")).resolve()
        self.catalog = self.root / "catalog"
        self._lock = threading.RLock()

    def list(self) -> list[SkillRecord]:
        with self._lock:
            if not self.catalog.exists():
                return []
            records = [
                self._read_path(path)
                for path in self.catalog.glob("*/.skill.json")
                if not path.parent.name.startswith(".")
            ]
            return sorted(records, key=lambda item: item.name)

    def get(self, name: str) -> SkillRecord:
        self._validate_name(name)
        with self._lock:
            path = self._skill_dir(name) / ".skill.json"
            if not path.is_file():
                raise KeyError(name)
            return self._read_path(path)

    def create(
        self,
        *,
        name: str,
        description: str,
        instructions: str,
        resources: dict[str, str] | None = None,
        assigned_agents: list[str] | None = None,
        enabled: bool = True,
    ) -> SkillRecord:
        record = SkillRecord(
            name=name,
            description=description,
            instructions=instructions,
            resources=resources or {},
            assigned_agents=assigned_agents or [],
            enabled=enabled,
        )
        with self._lock:
            if self._skill_dir(name).exists():
                raise FileExistsError(name)
            self._write_record(record, replace=False)
        return record

    def update(self, name: str, **changes: Any) -> SkillRecord:
        current = self.get(name)
        if "name" in changes and changes["name"] != name:
            raise ValueError("renaming a skill is not supported")
        payload = current.model_dump()
        payload.update({key: value for key, value in changes.items() if value is not None})
        payload["name"] = name
        payload["version"] = current.version + 1
        payload["created_at"] = current.created_at
        payload["updated_at"] = utc_now()
        updated = SkillRecord.model_validate(payload)
        with self._lock:
            self._write_record(updated, replace=True)
        return updated

    def delete(self, name: str) -> None:
        self._validate_name(name)
        with self._lock:
            target = self._skill_dir(name)
            if not target.is_dir():
                raise KeyError(name)
            shutil.rmtree(target)

    def attach(self, name: str, agent: str) -> SkillRecord:
        if agent not in AGENT_ROLES:
            raise ValueError(f"unknown agent role: {agent}")
        record = self.get(name)
        if agent in record.assigned_agents:
            return record
        return self.update(name, assigned_agents=[*record.assigned_agents, agent])

    def detach(self, name: str, agent: str) -> SkillRecord:
        record = self.get(name)
        if agent not in record.assigned_agents:
            return record
        return self.update(
            name,
            assigned_agents=[item for item in record.assigned_agents if item != agent],
        )

    def for_agent(self, agent: str) -> list[SkillRecord]:
        if agent not in AGENT_ROLES:
            raise ValueError(f"unknown agent role: {agent}")
        records = [record for record in self.list() if record.enabled]
        by_name = {record.name: record for record in records}
        configured_names = get_role_skills(agent) or []
        configured = [by_name[name] for name in configured_names if name in by_name]
        missing = [name for name in configured_names if name not in by_name]
        if missing:
            logger.warning("Configured agent skills are missing", agent=agent, skills=missing)
        managed = [record for record in records if agent in record.assigned_agents]
        mode = get_role_skills_mode(agent)
        if mode == "configured":
            return configured
        if mode == "managed":
            return managed
        merged = {record.name: record for record in configured}
        merged.update({record.name: record for record in managed})
        return list(merged.values())

    def materialize(self, agent: str, destination: str | Path) -> list[str]:
        """Copy only assigned skills into a Deep Agents skill-source directory."""
        destination = Path(destination).absolute()
        if destination.is_symlink():
            destination.unlink()
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = destination.parent / f".{destination.name}-staging-{uuid4().hex}"
        records = self.for_agent(agent)
        with self._lock:
            staging.mkdir(parents=True)
            try:
                for record in records:
                    source = self._skill_dir(record.name)
                    target = staging / record.name
                    shutil.copytree(
                        source,
                        target,
                        ignore=shutil.ignore_patterns(".skill.json"),
                    )
                if destination.exists():
                    shutil.rmtree(destination)
                os.replace(staging, destination)
            finally:
                if staging.exists():
                    shutil.rmtree(staging)
        return [record.name for record in records]

    def import_directory(
        self,
        source: str | Path,
        *,
        assigned_agents: list[str] | None = None,
    ) -> SkillRecord:
        """Import a standard skill directory once without overwriting later edits."""
        source = Path(source).resolve()
        skill_file = source / "SKILL.md"
        if not skill_file.is_file():
            raise ValueError(f"missing SKILL.md in {source}")
        name, description, instructions = self._parse_skill_markdown(
            skill_file.read_text(encoding="utf-8")
        )
        try:
            return self.get(name)
        except KeyError:
            pass

        resources: dict[str, str] = {}
        for file_path in source.rglob("*"):
            if not file_path.is_file() or file_path == skill_file or file_path.name.startswith("."):
                continue
            relative = file_path.relative_to(source).as_posix()
            resources[relative] = file_path.read_text(encoding="utf-8")
        try:
            return self.create(
                name=name,
                description=description,
                instructions=instructions,
                resources=resources,
                assigned_agents=assigned_agents or [],
            )
        except FileExistsError:
            # Multiple API/worker containers may seed the shared volume at once.
            return self.get(name)

    def _write_record(self, record: SkillRecord, *, replace: bool) -> None:
        self.catalog.mkdir(parents=True, exist_ok=True)
        target = self._skill_dir(record.name)
        staging = self.catalog / f".{record.name}-staging-{uuid4().hex}"
        staging.mkdir(parents=True)
        try:
            skill_markdown = (
                "---\n"
                f"name: {json.dumps(record.name, ensure_ascii=False)}\n"
                f"description: {json.dumps(record.description, ensure_ascii=False)}\n"
                "---\n\n"
                f"{record.instructions.rstrip()}\n"
            )
            (staging / "SKILL.md").write_text(skill_markdown, encoding="utf-8")
            for resource_path, content in record.resources.items():
                output = staging.joinpath(*PurePosixPath(resource_path).parts)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(content, encoding="utf-8")
            (staging / ".skill.json").write_text(
                record.model_dump_json(indent=2),
                encoding="utf-8",
            )

            if target.exists():
                if not replace:
                    raise FileExistsError(record.name)
                backup = self.catalog / f".{record.name}-backup-{uuid4().hex}"
                os.replace(target, backup)
                try:
                    os.replace(staging, target)
                except Exception:
                    os.replace(backup, target)
                    raise
                finally:
                    if backup.exists():
                        shutil.rmtree(backup)
            else:
                os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)

    def _skill_dir(self, name: str) -> Path:
        self._validate_name(name)
        path = (self.catalog / name).resolve()
        if self.catalog.resolve() not in path.parents:
            raise ValueError("skill path escaped catalog root")
        return path

    @staticmethod
    def _validate_name(name: str) -> None:
        if not SKILL_NAME_PATTERN.fullmatch(name):
            raise ValueError("invalid skill name")

    @staticmethod
    def _read_path(path: Path) -> SkillRecord:
        return SkillRecord.model_validate_json(path.read_text(encoding="utf-8"))

    @staticmethod
    def _parse_skill_markdown(markdown: str) -> tuple[str, str, str]:
        if not markdown.startswith("---\n"):
            raise ValueError("SKILL.md must start with YAML frontmatter")
        try:
            frontmatter, instructions = markdown[4:].split("\n---\n", 1)
        except ValueError as exc:
            raise ValueError("SKILL.md frontmatter is not closed") from exc

        fields: dict[str, str] = {}
        for line in frontmatter.splitlines():
            key, separator, raw_value = line.partition(":")
            if not separator:
                continue
            raw_value = raw_value.strip()
            if raw_value.startswith('"'):
                value = json.loads(raw_value)
            else:
                value = raw_value
            fields[key.strip()] = value
        name = fields.get("name", "")
        description = fields.get("description", "")
        if not name or not description or not instructions.strip():
            raise ValueError("SKILL.md requires name, description, and instructions")
        return name, description, instructions.strip()


def seed_builtin_skills(manager: SkillManager) -> list[SkillRecord]:
    """Seed bundled defaults only when they do not already exist in the catalog."""
    builtin_root = Path(__file__).parent / "builtin_skills"
    if not builtin_root.is_dir():
        return []
    default_assignments = {
        "orchestrator-routing": ["orchestrator"],
        "research-evidence": ["researcher"],
        "risk-analysis": ["analyst"],
        "software-implementation": ["coder"],
        "clear-writing": ["writer"],
        "result-synthesis": ["synthesis"],
    }
    configured_assignments: dict[str, list[str]] = {}
    for agent in AGENT_ROLES:
        for skill_name in get_role_skills(agent) or []:
            configured_assignments.setdefault(skill_name, []).append(agent)
    return [
        manager.import_directory(
            skill_dir,
            assigned_agents=configured_assignments.get(
                skill_dir.name,
                default_assignments.get(skill_dir.name, []),
            ),
        )
        for skill_dir in sorted(builtin_root.iterdir())
        if skill_dir.is_dir() and not skill_dir.name.startswith(".")
    ]
