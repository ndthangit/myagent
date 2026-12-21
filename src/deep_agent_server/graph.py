"""Orchestrator graph: route -> Redis Pub/Sub specialists -> synthesize."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from uuid import uuid4

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field, model_validator

from deep_agent_server.agent_registry import SPECIALISTS, registry_summary
from deep_agent_server.llm_factory import (
    build_chat_model,
    get_role_model,
    get_role_option,
    get_role_prompt,
)
from deep_agent_server.langfuse_tracing import (
    langchain_config,
    observation_id,
    observe_agent_operation,
    session_trace_id,
    update_observation,
)
from deep_agent_server.prompts import ORCHESTRATOR_PROMPT, SYNTHESIS_PROMPT
from deep_agent_server.pubsub_dispatcher import DispatchContext, DispatchTask, RedisPubSubDispatcher
from deep_agent_server.pubsub_protocol import AgentResultEnvelope, normalize_session_uuid
from deep_agent_server.session_context_cache import session_conversation_context
from deep_agent_server.skill_manager import SkillManager
from deep_agent_server.workspace import session_identity

SpecialistName = Literal["researcher", "analyst", "coder", "writer"]
skill_manager = SkillManager()


class PlannedTask(BaseModel):
    agent: SpecialistName
    instruction: str = Field(min_length=3, max_length=8_000)


class DispatchPlan(BaseModel):
    summary: str = Field(default="", max_length=1_000)
    tasks: list[PlannedTask] = Field(min_length=1, max_length=len(SPECIALISTS))

    @model_validator(mode="after")
    def unique_specialists(self) -> "DispatchPlan":
        seen: set[str] = set()
        unique: list[PlannedTask] = []
        for task in self.tasks:
            if task.agent not in seen:
                seen.add(task.agent)
                unique.append(task)
        self.tasks = unique
        return self


class OrchestrationState(MessagesState):
    session_uuid: str
    request_id: str
    langfuse_trace_id: str
    user_id: str
    assistant_id: str
    session_context: str
    user_request: str
    plan: list[dict[str, str]]
    specialist_results: list[dict[str, object]]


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


def _latest_user_request(messages: list[AnyMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return _content(message)
    raise ValueError("No user message was provided")


def _instruction_skill_context(role: str) -> str:
    skills = skill_manager.for_agent(role)
    if not skills:
        return ""
    rendered = "\n\n".join(
        f"### Skill: {skill.name}\n{skill.description}\n\n{skill.instructions}"
        for skill in skills
    )
    return f"\n\nAssigned {role} skills:\n{rendered}"


@lru_cache(maxsize=1)
def _router_model():
    model = get_role_model("orchestrator", "openai:gpt-4.1-mini", "ORCHESTRATOR_MODEL")
    chat_model = build_chat_model("orchestrator", model)
    if isinstance(chat_model, ChatOpenAI):
        method = get_role_option(
            "orchestrator",
            "structured_method",
            "ORCHESTRATOR_STRUCTURED_METHOD",
        ) or "json_schema"
        if method not in {"function_calling", "json_mode", "json_schema"}:
            raise ValueError(
                "ORCHESTRATOR_STRUCTURED_METHOD must be function_calling, json_mode, or json_schema"
            )
        return chat_model.with_structured_output(DispatchPlan, method=method)
    return chat_model.with_structured_output(DispatchPlan)


@lru_cache(maxsize=1)
def _synthesis_model():
    model = get_role_model("synthesis", "openai:gpt-4.1-mini", "SYNTHESIS_MODEL")
    return build_chat_model("synthesis", model)


async def route_request(state: OrchestrationState, runtime: Runtime) -> dict:
    identity = session_identity(runtime)
    session_uuid = normalize_session_uuid(identity.thread_id)
    request_id = str(uuid4())
    trace_id = session_trace_id(session_uuid)
    user_request = _latest_user_request(state["messages"])
    session_context = await session_conversation_context(session_uuid, state["messages"])
    model = get_role_model("orchestrator", "openai:gpt-4.1-mini", "ORCHESTRATOR_MODEL")
    with observe_agent_operation(
        name="orchestrator.route",
        trace_id=trace_id,
        session_uuid=session_uuid,
        request_id=request_id,
        user_id=identity.user_id,
        assistant_id=identity.assistant_id,
        agent="orchestrator",
        input={"user_request": user_request},
    ) as observation:
        plan = await _router_model().ainvoke(
            [
                SystemMessage(
                    content=(
                        f"{get_role_prompt('orchestrator', ORCHESTRATOR_PROMPT)}\n\n"
                        f"Available specialists:\n{registry_summary()}"
                        f"{_instruction_skill_context('orchestrator')}"
                    )
                ),
                HumanMessage(
                    content=(
                        f"Session UUID: {session_uuid}\n\n"
                        f"Shared session conversation:\n{session_context}\n\n"
                        f"Current user request:\n{user_request}"
                    )
                ),
            ],
            config=langchain_config(
                run_name="orchestrator-route-llm",
                session_uuid=session_uuid,
                request_id=request_id,
                agent="orchestrator",
                model=model,
            ),
        )
        update_observation(
            observation,
            output=plan.model_dump() if isinstance(plan, DispatchPlan) else str(plan),
        )
    if not isinstance(plan, DispatchPlan):
        raise TypeError("Router model did not return a DispatchPlan")
    return {
        "user_request": user_request,
        "session_uuid": session_uuid,
        "request_id": request_id,
        "langfuse_trace_id": trace_id,
        "user_id": identity.user_id,
        "assistant_id": identity.assistant_id,
        "session_context": session_context,
        "plan": [task.model_dump() for task in plan.tasks],
    }


async def dispatch_specialists(state: OrchestrationState, runtime: Runtime) -> dict:
    identity = session_identity(runtime)
    request_id = state["request_id"]
    session_uuid = state["session_uuid"]
    with observe_agent_operation(
        name="orchestrator.dispatch",
        trace_id=state["langfuse_trace_id"],
        session_uuid=session_uuid,
        request_id=request_id,
        user_id=identity.user_id,
        assistant_id=identity.assistant_id,
        agent="orchestrator",
        input={"tasks": state["plan"]},
    ) as observation:
        results = await RedisPubSubDispatcher().dispatch(
            [DispatchTask(**task) for task in state["plan"]],
            DispatchContext(
                request_id=request_id,
                session_uuid=session_uuid,
                session_objective=state["session_context"],
                user_id=identity.user_id,
                assistant_id=identity.assistant_id,
                langfuse_trace_id=state["langfuse_trace_id"],
                langfuse_parent_span_id=observation_id(observation),
            ),
        )
        update_observation(
            observation,
            output=[
                {"agent": result.agent, "status": result.status, "task_id": result.task_id}
                for result in results
            ],
        )
    return {
        "session_uuid": session_uuid,
        "specialist_results": [result.model_dump() for result in results],
    }


async def synthesize(state: OrchestrationState) -> dict:
    reports = [AgentResultEnvelope.model_validate(item) for item in state["specialist_results"]]
    rendered = "\n\n".join(
        f"## {report.agent} [{report.status}]\n{report.content}" for report in reports
    )
    model = get_role_model("synthesis", "openai:gpt-4.1-mini", "SYNTHESIS_MODEL")
    with observe_agent_operation(
        name="orchestrator.synthesize",
        trace_id=state["langfuse_trace_id"],
        session_uuid=state["session_uuid"],
        request_id=state["request_id"],
        user_id=state["user_id"],
        assistant_id=state["assistant_id"],
        agent="synthesis",
        input={
            "user_request": state["user_request"],
            "specialists": [report.model_dump() for report in reports],
        },
    ) as observation:
        response = await _synthesis_model().ainvoke(
            [
                SystemMessage(
                    content=(
                        f"{get_role_prompt('synthesis', SYNTHESIS_PROMPT)}"
                        f"{_instruction_skill_context('synthesis')}"
                    )
                ),
                HumanMessage(
                    content=(
                        f"Session UUID: {state['session_uuid']}\n\n"
                        f"Shared session context:\n{state['session_context']}\n\n"
                        f"Current user request:\n{state['user_request']}\n\n"
                        f"Specialist reports:\n{rendered}"
                    )
                ),
            ],
            config=langchain_config(
                run_name="orchestrator-synthesis-llm",
                session_uuid=state["session_uuid"],
                request_id=state["request_id"],
                agent="synthesis",
                model=model,
            ),
        )
        content = _content(response)
        update_observation(observation, output={"response": content})
    return {"messages": [AIMessage(content=content)]}


builder = StateGraph(OrchestrationState)
builder.add_node("route_request", route_request)
builder.add_node("dispatch_specialists", dispatch_specialists)
builder.add_node("synthesize", synthesize)
builder.add_edge(START, "route_request")
builder.add_edge("route_request", "dispatch_specialists")
builder.add_edge("dispatch_specialists", "synthesize")
builder.add_edge("synthesize", END)

graph = builder.compile(name="orchestrator_agent")
