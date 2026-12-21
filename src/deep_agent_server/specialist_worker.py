"""Redis Pub/Sub worker that hosts independently configured specialist agents."""

from __future__ import annotations

import asyncio
from hashlib import sha256
import os
import socket
from contextlib import suppress
from uuid import uuid4

import structlog
from deepagents import create_deep_agent
from deepagents.backends.protocol import BackendProtocol
from langchain_core.messages import HumanMessage
from redis.asyncio import Redis

from deep_agent_server.agent_registry import SPECIALISTS, get_specialist
from deep_agent_server.langfuse_tracing import (
    flush_langfuse,
    langchain_config,
    observe_agent_operation,
    update_observation,
)
from deep_agent_server.mcp_config import load_role_mcp_tools, role_mcp_server_names
from deep_agent_server.pubsub_dispatcher import request_channel
from deep_agent_server.pubsub_protocol import AgentResultEnvelope, AgentTaskEnvelope
from deep_agent_server.sandbox import ContainerSandboxBackend, SandboxSettings, create_specialist_backend
from deep_agent_server.skill_manager import SkillManager, seed_builtin_skills
from deep_agent_server.workspace import specialist_workspace_path

logger = structlog.get_logger(__name__)


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, default)))
    except ValueError:
        return default


def enabled_specialists() -> list[str]:
    raw = os.getenv("SPECIALIST_AGENTS", ",".join(SPECIALISTS))
    names = list(dict.fromkeys(item.strip() for item in raw.split(",") if item.strip()))
    unknown = sorted(set(names) - set(SPECIALISTS))
    if unknown:
        raise ValueError(f"Unknown SPECIALIST_AGENTS: {', '.join(unknown)}")
    if not names:
        raise ValueError("SPECIALIST_AGENTS must contain at least one agent")
    return names


def message_content(message: object) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block if isinstance(block, str) else str(block.get("text", ""))
            for block in content
            if isinstance(block, (str, dict))
        )
    return str(content)


class SpecialistWorker:
    def __init__(self) -> None:
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.names = enabled_specialists()
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
        self.workspace_root = os.getenv("AGENT_WORKSPACE_ROOT", "/workspaces")
        self.claim_ttl = _int_env("SPECIALIST_CLAIM_TTL_SECONDS", 600)
        self.workspace_lease_wait = _int_env("SANDBOX_WORKSPACE_LEASE_WAIT_SECONDS", 10)
        self.sandbox_settings = SandboxSettings.from_env()
        self.workspace_lease_ttl = max(
            self.claim_ttl,
            self.sandbox_settings.task_timeout_seconds + 60,
        )
        self.semaphore = asyncio.Semaphore(_int_env("SPECIALIST_MAX_CONCURRENCY", 4))
        self.tasks: set[asyncio.Task[None]] = set()
        self.skill_manager = SkillManager()
        seed_builtin_skills(self.skill_manager)

    async def run(self) -> None:
        client = Redis.from_url(self.redis_url, decode_responses=True)
        pubsub = client.pubsub(ignore_subscribe_messages=True)
        channels = [request_channel(name) for name in self.names]
        await pubsub.subscribe(*channels)
        logger.info(
            "Specialist Pub/Sub worker started",
            worker_id=self.worker_id,
            agents=self.names,
            channels=channels,
        )
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    envelope = AgentTaskEnvelope.from_json(message["data"])
                except (ValueError, TypeError):
                    logger.warning("Ignoring invalid specialist task", channel=message.get("channel"))
                    continue
                task = asyncio.create_task(self._claim_and_process(client, envelope))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        except asyncio.CancelledError:
            pass
        finally:
            for task in self.tasks:
                task.cancel()
            if self.tasks:
                await asyncio.gather(*self.tasks, return_exceptions=True)
            await pubsub.aclose()
            await client.aclose()
            flush_langfuse()
            logger.info("Specialist Pub/Sub worker stopped", worker_id=self.worker_id)

    async def _claim_and_process(self, client: Redis, envelope: AgentTaskEnvelope) -> None:
        prefix = os.getenv("REDIS_AGENT_CHANNEL_PREFIX", "agents")
        claimed = await client.set(
            f"{prefix}:claims:{envelope.task_id}",
            self.worker_id,
            nx=True,
            ex=self.claim_ttl,
        )
        if not claimed:
            return

        async with self.semaphore:
            config = get_specialist(envelope.agent)
            lease_scope = sha256(
                "\0".join(
                    (
                        envelope.user_id,
                        envelope.assistant_id,
                        envelope.agent_thread_id,
                        envelope.agent,
                    )
                ).encode("utf-8")
            ).hexdigest()
            lease_key = f"{prefix}:workspace-leases:{lease_scope}"
            lease_owner = f"{self.worker_id}:{envelope.task_id}"
            backend: BackendProtocol | None = None
            try:
                acquired = await self._acquire_workspace_lease(client, lease_key, lease_owner)
                if not acquired:
                    raise TimeoutError(
                        f"Workspace for specialist '{envelope.agent}' is busy; retry the request."
                    )
                with observe_agent_operation(
                    name=f"specialist.{envelope.agent}",
                    trace_id=envelope.langfuse_trace_id,
                    parent_span_id=envelope.langfuse_parent_span_id,
                    session_uuid=envelope.session_uuid,
                    request_id=envelope.request_id,
                    user_id=envelope.user_id,
                    assistant_id=envelope.assistant_id,
                    agent=envelope.agent,
                    input={"task_id": envelope.task_id, "instruction": envelope.instruction},
                ) as observation:
                    workspace = specialist_workspace_path(
                        self.workspace_root,
                        user_id=envelope.user_id,
                        assistant_id=envelope.assistant_id,
                        thread_id=envelope.agent_thread_id,
                        agent=envelope.agent,
                    )
                    assigned_skills = self.skill_manager.materialize(
                        envelope.agent,
                        workspace / "skills",
                    )
                    mcp_tools = await load_role_mcp_tools(envelope.agent)
                    backend = await create_specialist_backend(
                        role=envelope.agent,
                        task_id=envelope.task_id,
                        workspace=workspace,
                        settings=self.sandbox_settings,
                    )
                    is_container_sandbox = isinstance(backend, ContainerSandboxBackend)
                    system_prompt = config.system_prompt
                    if is_container_sandbox:
                        system_prompt += (
                            "\n\nYour isolated execution workspace is /workspace. "
                            "Use absolute paths below /workspace for all file operations and commands. "
                            "Network access is disabled unless policy explicitly enables it."
                        )
                    agent = create_deep_agent(
                        model=config.create_model(),
                        tools=[*config.tools(), *mcp_tools],
                        system_prompt=system_prompt,
                        backend=backend,
                        skills=(
                            [backend.skills_path]
                            if assigned_skills and is_container_sandbox
                            else (["/skills/"] if assigned_skills else None)
                        ),
                        name=f"specialist_{config.name}",
                    )
                    if mcp_tools:
                        logger.info(
                            "Specialist received role-scoped MCP tools",
                            agent=envelope.agent,
                            servers=role_mcp_server_names(envelope.agent),
                            tools=[tool.name for tool in mcp_tools],
                        )
                    invocation = agent.ainvoke(
                        {
                            "messages": [
                                HumanMessage(
                                    content=(
                                        f"Session UUID: {envelope.session_uuid}\n"
                                        f"Your agent thread ID: {envelope.agent_thread_id}\n\n"
                                        "Shared session objective and conversation context:\n"
                                        f"{envelope.session_objective}\n\n"
                                        f"Your delegated task:\n{envelope.instruction}\n\n"
                                        "Return a self-contained report to the synthesis agent."
                                    )
                                )
                            ]
                        },
                        config=langchain_config(
                            run_name=f"specialist-{envelope.agent}-agent",
                            session_uuid=envelope.session_uuid,
                            request_id=envelope.request_id,
                            agent=envelope.agent,
                            model=config.model,
                            configurable={
                                "thread_id": envelope.agent_thread_id,
                                "session_uuid": envelope.session_uuid,
                                "request_id": envelope.request_id,
                            },
                        ),
                    )
                    if is_container_sandbox:
                        async with asyncio.timeout(self.sandbox_settings.task_timeout_seconds):
                            result = await invocation
                    else:
                        result = await invocation
                    messages = result.get("messages", [])
                    content = (
                        message_content(messages[-1])
                        if messages
                        else "Specialist returned no message."
                    )
                    if is_container_sandbox:
                        await backend.pull_workspace(workspace)
                    update_observation(observation, output={"content": content})
                response = AgentResultEnvelope(
                    task_id=envelope.task_id,
                    request_id=envelope.request_id,
                    session_uuid=envelope.session_uuid,
                    agent_thread_id=envelope.agent_thread_id,
                    langfuse_trace_id=envelope.langfuse_trace_id,
                    agent=envelope.agent,
                    status="ok",
                    content=content,
                    model=config.model,
                    worker_id=self.worker_id,
                )
            except Exception as exc:
                logger.exception(
                    "Specialist task failed",
                    worker_id=self.worker_id,
                    task_id=envelope.task_id,
                    agent=envelope.agent,
                )
                response = AgentResultEnvelope(
                    task_id=envelope.task_id,
                    request_id=envelope.request_id,
                    session_uuid=envelope.session_uuid,
                    agent_thread_id=envelope.agent_thread_id,
                    langfuse_trace_id=envelope.langfuse_trace_id,
                    agent=envelope.agent,
                    status="error",
                    content=f"{type(exc).__name__}: {exc}",
                    model=config.model,
                    worker_id=self.worker_id,
                )
            finally:
                if isinstance(backend, ContainerSandboxBackend):
                    await backend.aclose()
                await self._release_workspace_lease(client, lease_key, lease_owner)
            await client.publish(envelope.response_channel, response.to_json())

    async def _acquire_workspace_lease(
        self,
        client: Redis,
        key: str,
        owner: str,
    ) -> bool:
        deadline = asyncio.get_running_loop().time() + self.workspace_lease_wait
        while True:
            acquired = await client.set(key, owner, nx=True, ex=self.workspace_lease_ttl)
            if acquired:
                return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.2)

    @staticmethod
    async def _release_workspace_lease(client: Redis, key: str, owner: str) -> None:
        await client.eval(
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end",
            1,
            key,
            owner,
        )


async def main() -> None:
    worker = SpecialistWorker()
    task = asyncio.create_task(worker.run())
    try:
        await task
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


if __name__ == "__main__":
    asyncio.run(main())
