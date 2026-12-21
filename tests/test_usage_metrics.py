from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from deep_agent_server.usage_metrics import UsageMetricsCallback, result_model, token_usage


def result_with_message(*, usage=None, response_metadata=None, llm_output=None):
    message = AIMessage(
        content="done",
        usage_metadata=usage,
        response_metadata=response_metadata or {},
    )
    generation = ChatGeneration(message=message)
    return LLMResult(generations=[[generation]], llm_output=llm_output)


class UsageMetricsTests(unittest.IsolatedAsyncioTestCase):
    def test_reads_normalized_message_usage(self) -> None:
        result = result_with_message(
            usage={"input_tokens": 123, "output_tokens": 45, "total_tokens": 168}
        )
        self.assertEqual(token_usage(result), (123, 45))

    def test_falls_back_to_provider_usage_and_model(self) -> None:
        result = result_with_message(
            response_metadata={
                "model_name": "provider-model-v2",
                "token_usage": {"prompt_tokens": 20, "completion_tokens": 7},
            }
        )
        self.assertEqual(token_usage(result), (20, 7))
        self.assertEqual(result_model(result), "provider-model-v2")

    async def test_callback_records_configured_model(self) -> None:
        store = SimpleNamespace(record=AsyncMock())
        callback = UsageMetricsCallback("openai:gpt-test", store=store)
        result = result_with_message(
            usage={"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}
        )

        await callback.on_llm_end(result)

        store.record.assert_awaited_once_with("openai:gpt-test", 9, 4)

    async def test_metrics_failure_does_not_break_model_run(self) -> None:
        store = SimpleNamespace(record=AsyncMock(side_effect=RuntimeError("redis down")))
        callback = UsageMetricsCallback("test-model", store=store)

        await callback.on_llm_end(result_with_message(usage=None))

        store.record.assert_awaited_once_with("test-model", 0, 0)


if __name__ == "__main__":
    unittest.main()
