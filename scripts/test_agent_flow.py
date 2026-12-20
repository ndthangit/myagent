"""Run one small end-to-end multi-agent task against the local Aegra server."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from typing import Any
from uuid import uuid4

from langgraph_sdk import get_client

DEFAULT_TASK = """Chúng tôi chuẩn bị phát triển tính năng “nhắc việc thông minh” cho
ứng dụng quản lý công việc, nhưng yêu cầu hiện còn mơ hồ. Hãy để researcher,
analyst, coder và writer cùng phân tích cách hiểu đúng nhu cầu người dùng trước
khi phát triển: cần hỏi những câu gì, cách chuyển câu trả lời thành user story và
acceptance criteria, và cách xác nhận lại trước khi code. Kết quả cuối cùng là một
checklist ngắn, thực tế cho product team."""


def message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return str(message)
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block if isinstance(block, str) else str(block.get("text", ""))
            for block in content
            if isinstance(block, (str, dict))
        )
    return str(content)


async def run(server_url: str, assistant_id: str, task: str) -> int:
    client = get_client(url=server_url)
    session_uuid = str(uuid4())
    await client.threads.create(thread_id=session_uuid)

    events: Counter[str] = Counter()
    final_state: dict[str, Any] | None = None
    print(f"session_uuid={session_uuid}", flush=True)
    print(f"task={task}", flush=True)
    print("stream:", flush=True)
    async for part in client.runs.stream(
        session_uuid,
        assistant_id,
        input={"messages": [{"type": "human", "content": task}]},
        stream_mode="values",
        durability="sync",
    ):
        event = str(part.event)
        events[event] += 1
        print(f"  {event}", flush=True)
        if event == "values" and isinstance(part.data, dict):
            final_state = part.data
        if event == "error":
            print(f"error={part.data}")
            return 1

    messages = final_state.get("messages", []) if final_state else []
    if not messages:
        print("error=run completed without a final message")
        return 1

    specialist_results = final_state.get("specialist_results", []) if final_state else []
    if not specialist_results:
        print("error=run completed without specialist results")
        return 1
    specialist_statuses = {
        str(result.get("agent", "unknown")): str(result.get("status", "unknown"))
        for result in specialist_results
        if isinstance(result, dict)
    }
    print(f"specialist_statuses={specialist_statuses}")

    print("\nfinal_answer:\n")
    print(message_text(messages[-1]))
    print(f"\nevent_counts={dict(events)}")
    failed = [agent for agent, status in specialist_statuses.items() if status != "ok"]
    if failed:
        print(f"error=specialists failed: {', '.join(failed)}")
        return 1
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-url", default="http://localhost:2026")
    parser.add_argument("--assistant-id", default="agent")
    parser.add_argument("--task", default=DEFAULT_TASK)
    args = parser.parse_args()
    return asyncio.run(run(args.server_url, args.assistant_id, args.task))


if __name__ == "__main__":
    raise SystemExit(main())
