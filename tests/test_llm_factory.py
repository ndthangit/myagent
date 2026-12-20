"""Tests for role-specific OpenAI-compatible LLM connections."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from langchain_openai import ChatOpenAI

from deep_agent_server.llm_factory import (
    build_chat_model,
    get_role_description,
    get_role_model,
    get_role_prompt,
    get_role_skills,
    get_role_skills_mode,
    resolve_llm_settings,
)


class LLMFactoryTest(unittest.TestCase):
    def test_builds_internal_openai_compatible_model(self) -> None:
        environment = {
            "OPENAI_COMPATIBLE_BASE_URL": "http://internal-llm:8000/v1/",
            "OPENAI_COMPATIBLE_API_KEY": "internal-key",
            "OPENAI_COMPATIBLE_TIMEOUT_SECONDS": "45",
            "OPENAI_COMPATIBLE_MAX_RETRIES": "4",
            "OPENAI_COMPATIBLE_HEADERS_JSON": '{"X-Tenant":"agents"}',
        }
        with patch.dict(os.environ, environment, clear=False):
            settings = resolve_llm_settings("researcher", "openai:qwen2.5-14b")
            model = build_chat_model("researcher", "openai:qwen2.5-14b")

        self.assertTrue(settings.is_openai_compatible)
        self.assertEqual(settings.base_url, "http://internal-llm:8000/v1")
        self.assertEqual(settings.timeout, 45)
        self.assertEqual(settings.max_retries, 4)
        self.assertEqual(settings.default_headers, {"X-Tenant": "agents"})
        self.assertIsInstance(model, ChatOpenAI)
        self.assertEqual(model.model_name, "qwen2.5-14b")
        self.assertEqual(model.openai_api_base, "http://internal-llm:8000/v1")

    def test_role_endpoint_overrides_shared_endpoint(self) -> None:
        environment = {
            "OPENAI_COMPATIBLE_BASE_URL": "http://shared:8000/v1",
            "CODER_OPENAI_BASE_URL": "http://code-model:9000/v1",
            "CODER_OPENAI_API_KEY": "code-key",
        }
        with patch.dict(os.environ, environment, clear=False):
            settings = resolve_llm_settings("coder", "deepseek-coder")

        self.assertEqual(settings.base_url, "http://code-model:9000/v1")
        self.assertEqual(settings.api_key, "code-key")

    def test_rejects_non_object_headers(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OPENAI_COMPATIBLE_BASE_URL": "http://internal:8000/v1",
                "ANALYST_OPENAI_HEADERS_JSON": "[]",
            },
            clear=False,
        ):
            with self.assertRaisesRegex(ValueError, "JSON object"):
                resolve_llm_settings("analyst", "local-model")

    def test_loads_model_endpoint_and_key_reference_from_toml(self) -> None:
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "models.toml"
            config_path.write_text(
                """
[defaults]
base_url = "http://shared-llm:8000/v1"
api_key_env = "INTERNAL_TEST_LLM_KEY"
timeout_seconds = 75
max_retries = 3

[agents.coder]
model = "qwen-coder-local"
temperature = 0.0
description = "Configured coder"
system_prompt = "Configured coder prompt"
skills_mode = "configured"
skills = ["software-implementation", "review-python"]

[agents.orchestrator]
model = "router-local"
structured_method = "json_mode"
""".strip(),
                encoding="utf-8",
            )
            environment = {
                "LLM_CONFIG_FILE": str(config_path),
                "INTERNAL_TEST_LLM_KEY": "test-secret",
                "CODER_MODEL": "",
                "MODEL": "",
                "OPENAI_COMPATIBLE_BASE_URL": "",
                "OPENAI_COMPATIBLE_API_KEY": "",
            }
            with patch.dict(os.environ, environment, clear=False):
                settings = resolve_llm_settings("coder")
                model_name = get_role_model("orchestrator")
                prompt = get_role_prompt("coder", "fallback")
                description = get_role_description("coder", "fallback")
                skills = get_role_skills("coder")
                skills_mode = get_role_skills_mode("coder")

        self.assertEqual(settings.model, "qwen-coder-local")
        self.assertEqual(settings.base_url, "http://shared-llm:8000/v1")
        self.assertEqual(settings.api_key, "test-secret")
        self.assertEqual(settings.temperature, 0.0)
        self.assertEqual(settings.timeout, 75)
        self.assertEqual(settings.max_retries, 3)
        self.assertEqual(model_name, "router-local")
        self.assertEqual(prompt, "Configured coder prompt")
        self.assertEqual(description, "Configured coder")
        self.assertEqual(skills, ["software-implementation", "review-python"])
        self.assertEqual(skills_mode, "configured")


if __name__ == "__main__":
    unittest.main()
