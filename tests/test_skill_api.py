"""HTTP contract tests for the skill management API."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import deep_agent_server.skill_api as skill_api
from deep_agent_server.skill_manager import SkillManager


class SkillApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        config_path = Path(self.temporary.name) / "llm-config.toml"
        config_path.write_text("[defaults]\n\n[agents]\n", encoding="utf-8")
        self.previous_manager = skill_api.manager
        skill_api.manager = SkillManager(self.temporary.name)
        app = FastAPI()
        app.include_router(skill_api.router)
        self.client = TestClient(app)
        self.environment = patch.dict(
            os.environ,
            {
                "SKILL_ADMIN_TOKEN": "admin-secret",
                "LLM_CONFIG_FILE": str(config_path),
            },
        )
        self.environment.start()

    def tearDown(self) -> None:
        self.environment.stop()
        skill_api.manager = self.previous_manager
        self.temporary.cleanup()

    def test_crud_and_assignment_routes_require_admin_token(self) -> None:
        payload = {
            "name": "write-release-notes",
            "description": "Create concise release notes from a list of changes.",
            "instructions": "Group changes by impact and write concise release notes.",
        }
        unauthorized = self.client.post("/admin/skills", json=payload)
        self.assertEqual(unauthorized.status_code, 401)

        headers = {"X-Skill-Admin-Token": "admin-secret"}
        created = self.client.post("/admin/skills", json=payload, headers=headers)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["version"], 1)

        attached = self.client.put(
            "/admin/skills/write-release-notes/agents/writer",
            headers=headers,
        )
        self.assertEqual(attached.status_code, 200)
        self.assertEqual(attached.json()["assigned_agents"], ["writer"])

        orchestrator = self.client.put(
            "/admin/skills/write-release-notes/agents/orchestrator",
            headers=headers,
        )
        self.assertEqual(orchestrator.status_code, 200)
        self.assertEqual(
            orchestrator.json()["assigned_agents"],
            ["writer", "orchestrator"],
        )

        assigned = self.client.get(
            "/admin/skills/agents/writer/assigned",
            headers=headers,
        )
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual(assigned.json()[0]["name"], "write-release-notes")

        deleted = self.client.delete("/admin/skills/write-release-notes", headers=headers)
        self.assertEqual(deleted.status_code, 204)


if __name__ == "__main__":
    unittest.main()
