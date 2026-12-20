"""Tests for skill CRUD, assignment, and agent-specific materialization."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from deep_agent_server.skill_manager import SkillManager, seed_builtin_skills


class SkillManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.config_path = Path(self.temporary.name) / "llm-config.toml"
        self.config_path.write_text("[defaults]\n\n[agents]\n", encoding="utf-8")
        self.environment = patch.dict(
            os.environ,
            {"LLM_CONFIG_FILE": str(self.config_path)},
            clear=False,
        )
        self.environment.start()
        self.manager = SkillManager(self.temporary.name)

    def tearDown(self) -> None:
        self.environment.stop()
        self.temporary.cleanup()

    def test_skill_lifecycle_and_agent_isolation(self) -> None:
        created = self.manager.create(
            name="review-python",
            description="Review Python code for correctness and maintainability.",
            instructions="Review the requested Python code and report concrete findings.",
            resources={"references/checklist.md": "# Review checklist\n\n- Correctness\n- Tests\n"},
            assigned_agents=["coder"],
        )
        self.assertEqual(created.version, 1)
        self.assertEqual(self.manager.for_agent("coder")[0].name, "review-python")
        self.assertEqual(self.manager.for_agent("researcher"), [])

        with TemporaryDirectory() as output_root:
            coder_names = self.manager.materialize("coder", f"{output_root}/coder/skills")
            researcher_names = self.manager.materialize(
                "researcher",
                f"{output_root}/researcher/skills",
            )
            self.assertEqual(coder_names, ["review-python"])
            self.assertEqual(researcher_names, [])

            skill_file = self.manager.get("review-python")
            self.assertEqual(skill_file.assigned_agents, ["coder"])
            with open(
                f"{output_root}/coder/skills/review-python/SKILL.md",
                encoding="utf-8",
            ) as handle:
                markdown = handle.read()
            self.assertIn('name: "review-python"', markdown)
            self.assertIn("Review the requested Python code", markdown)

        attached = self.manager.attach("review-python", "analyst")
        self.assertEqual(attached.version, 2)
        self.assertEqual(attached.assigned_agents, ["coder", "analyst"])

        disabled = self.manager.update("review-python", enabled=False)
        self.assertEqual(disabled.version, 3)
        self.assertEqual(self.manager.for_agent("coder"), [])

        self.manager.delete("review-python")
        self.assertEqual(self.manager.list(), [])

    def test_rejects_resource_path_traversal(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid resource path"):
            self.manager.create(
                name="unsafe-skill",
                description="A deliberately invalid skill for validation.",
                instructions="Do something.",
                resources={"references/../../outside.txt": "unsafe"},
            )

    def test_builtin_orchestrator_skill_is_seeded_and_assigned(self) -> None:
        seeded = seed_builtin_skills(self.manager)
        self.assertEqual(
            [item.name for item in seeded],
            [
                "clear-writing",
                "orchestrator-routing",
                "research-evidence",
                "result-synthesis",
                "risk-analysis",
                "software-implementation",
            ],
        )

        assigned = self.manager.for_agent("orchestrator")
        self.assertEqual([item.name for item in assigned], ["orchestrator-routing"])
        self.assertIn("one self-contained task", assigned[0].instructions)

        # Seeding again preserves the same managed record rather than creating a duplicate.
        seeded_again = seed_builtin_skills(self.manager)
        self.assertEqual(seeded_again[0].version, 1)
        self.assertEqual(len(self.manager.list()), 6)

    def test_configured_mode_isolates_each_agents_skill_allowlist(self) -> None:
        self.manager.create(
            name="coder-only",
            description="Skill intended only for the coder role.",
            instructions="Apply coder-specific instructions.",
            assigned_agents=["coder", "researcher"],
        )
        self.manager.create(
            name="research-only",
            description="Skill intended only for the researcher role.",
            instructions="Apply researcher-specific instructions.",
            assigned_agents=["coder", "researcher"],
        )
        self.config_path.write_text(
            """
[defaults]

[agents.coder]
skills_mode = "configured"
skills = ["coder-only"]

[agents.researcher]
skills_mode = "configured"
skills = ["research-only"]
""".strip(),
            encoding="utf-8",
        )

        self.assertEqual([item.name for item in self.manager.for_agent("coder")], ["coder-only"])
        self.assertEqual(
            [item.name for item in self.manager.for_agent("researcher")],
            ["research-only"],
        )


if __name__ == "__main__":
    unittest.main()
