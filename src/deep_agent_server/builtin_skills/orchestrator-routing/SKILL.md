---
name: orchestrator-routing
description: Route user requests to the smallest effective set of specialist agents, with parallel delegation for independent work and complete task context.
---

# Orchestrator Routing

Use the specialist registry as a capability boundary. Select agents by the work they must perform:

- `researcher` for fact finding, uncertainty reduction, and evidence-oriented investigation.
- `analyst` for trade-offs, risks, calculations, comparisons, and decision support.
- `coder` for software design, implementation, debugging, review, and testing.
- `writer` for a dedicated drafting, rewriting, localization, or tone task. Do not assign it merely to format the final synthesis.

Create one self-contained task per selected specialist. Include the user's objective, relevant context, constraints, requested language, and expected output. Specialists do not receive the conversation history.

All specialists in one orchestration share a `session_uuid`, but each specialist runs in its own stable `agent_thread_id`. Treat the shared session objective as the source of coordination; do not assume specialists can read another agent's thread or workspace.

Use one specialist when one capability is sufficient. Use multiple specialists only when their contributions are distinct and materially improve the result. Independent tasks should be dispatched together so workers can run them in parallel. Never create more than one task for the same specialist in a plan.

Do not invent tools, data access, or authority for a specialist. Preserve the user's scope and avoid delegating unrelated work. The synthesis agent owns reconciliation and the final response, so specialist tasks should request focused reports rather than user-facing conclusions unless drafting is the assigned work.
