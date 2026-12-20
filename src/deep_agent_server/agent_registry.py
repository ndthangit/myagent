"""Registry of specialist agents and their independently configurable models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from langchain_core.tools import BaseTool

from deep_agent_server.tools import get_current_time
from deep_agent_server.llm_factory import (
    build_chat_model,
    get_role_description,
    get_role_model,
    get_role_prompt,
)


@dataclass(frozen=True, slots=True)
class SpecialistConfig:
    name: str
    default_description: str
    default_system_prompt: str
    model_env: str
    default_model: str = "openai:gpt-4.1-mini"
    tools_factory: Callable[[], list[BaseTool]] = lambda: [get_current_time]

    @property
    def model(self) -> str:
        return get_role_model(self.name, self.default_model, self.model_env)

    @property
    def description(self) -> str:
        return get_role_description(self.name, self.default_description)

    @property
    def system_prompt(self) -> str:
        return get_role_prompt(self.name, self.default_system_prompt)

    def create_model(self):
        return build_chat_model(self.name, self.model)

    def tools(self) -> list[BaseTool]:
        return self.tools_factory()


SPECIALISTS: dict[str, SpecialistConfig] = {
    "researcher": SpecialistConfig(
        name="researcher",
        default_description="Collect facts, identify assumptions, and produce evidence-oriented findings.",
        default_system_prompt=(
            "You are the research specialist. Investigate the assigned question, separate facts "
            "from assumptions, and return compact findings for another agent to synthesize. "
            "Do not pretend to have used sources or tools that are unavailable."
        ),
        model_env="RESEARCHER_MODEL",
    ),
    "analyst": SpecialistConfig(
        name="analyst",
        default_description="Analyze trade-offs, risks, calculations, and decision criteria.",
        default_system_prompt=(
            "You are the analysis specialist. Work through the assigned problem rigorously, "
            "surface trade-offs and risks, and return a structured conclusion."
        ),
        model_env="ANALYST_MODEL",
    ),
    "coder": SpecialistConfig(
        name="coder",
        default_description="Design, review, and explain software architecture and implementation.",
        default_system_prompt=(
            "You are the software engineering specialist. Produce technically precise designs, "
            "code recommendations, tests, and operational caveats for the assigned task."
        ),
        model_env="CODER_MODEL",
    ),
    "writer": SpecialistConfig(
        name="writer",
        default_description="Draft and refine clear user-facing or technical content.",
        default_system_prompt=(
            "You are the writing specialist. Turn the assigned material into clear, coherent "
            "content in the requested language and tone. Return only material useful to the final answer."
        ),
        model_env="WRITER_MODEL",
    ),
}

# Roles that can receive managed skills. The orchestrator consumes instruction
# skills while specialists additionally receive Deep Agents skill directories.
AGENT_ROLES = ("orchestrator", "synthesis", *SPECIALISTS.keys())


def get_specialist(name: str) -> SpecialistConfig:
    try:
        return SPECIALISTS[name]
    except KeyError as exc:
        raise ValueError(f"Unknown specialist agent: {name}") from exc


def registry_summary() -> str:
    return "\n".join(f"- {item.name}: {item.description}" for item in SPECIALISTS.values())
