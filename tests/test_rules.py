import os
import tempfile
import unittest
from pathlib import Path

from gcx import rules
from gcx.knowledge import shared
from gcx.router import request, task_prompt
from gcx.state import empty, enqueue


class RuleBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "src" / "feature").mkdir(parents=True)
        (self.root / ".git").mkdir()

    def test_reads_repository_scope_in_order_and_honors_override(self):
        (self.root / "AGENTS.md").write_text("# Root\nUse the existing storage layer.\n", encoding="utf-8")
        (self.root / "src" / "AGENTS.md").write_text("This file is replaced.\n", encoding="utf-8")
        (self.root / "src" / "AGENTS.override.md").write_text(
            "# Feature\nKeep the public API stable.\n", encoding="utf-8")
        path = self.root / "src" / "feature"
        self.assertEqual(rules.files(path), ["AGENTS.md", "src/AGENTS.override.md"])
        result = rules.snapshot(path)
        self.assertEqual(result["files"], rules.files(path))
        self.assertIn("Use the existing storage layer.", result["text"])
        self.assertIn("Keep the public API stable.", result["text"])
        self.assertNotIn("This file is replaced.", result["text"])

    def test_non_git_folder_does_not_walk_into_parent_user_directories(self):
        parent = Path(self.tmp.name)
        (parent / "AGENTS.md").write_text("Parent rule.\n", encoding="utf-8")
        workspace = parent / "plain"
        workspace.mkdir()
        self.assertEqual(rules.files(workspace), [])
        (workspace / "AGENTS.md").write_text("Local rule.\n", encoding="utf-8")
        self.assertEqual(rules.files(workspace), ["AGENTS.md"])
        self.assertIn("Local rule.", rules.snapshot(workspace)["text"])
        self.assertNotIn("Parent rule.", rules.snapshot(workspace)["text"])

    def test_snapshot_redacts_sensitive_lines_and_has_a_hard_budget(self):
        lines = ["Useful rule " + str(i) for i in range(100)]
        lines.extend(["api_key=hidden", r"Use C:\private\folder", "Keep tests reproducible."])
        (self.root / "AGENTS.md").write_text("\n".join(lines), encoding="utf-8")
        result = rules.snapshot(self.root, budget=120)
        self.assertLessEqual(len(result["text"].encode("utf-16-le")) // 2, 120)
        self.assertTrue(result["redacted"])
        self.assertTrue(result["truncated"])
        self.assertNotIn("api_key", result["text"])
        self.assertNotIn(r"C:\private", result["text"])

    def test_invalid_or_missing_workspace_is_safe(self):
        self.assertEqual(rules.files(self.root / "missing"), [])
        self.assertIsNone(rules.snapshot(self.root / "missing"))

    def test_linked_rules_and_multiline_private_material_are_excluded(self):
        outside = self.root.parent / "external.txt"
        outside.write_text("Do not bridge this file.", encoding="utf-8")
        os.link(outside, self.root / "AGENTS.override.md")
        target = self.root / "AGENTS.md"
        target.write_text("Keep stable.\ntoken=secret\nBearer example\nUse /home/user/file", encoding="utf-8")
        result = rules.snapshot(self.root)
        self.assertEqual(result["files"], ["AGENTS.md"])
        self.assertTrue(result["redacted"])
        self.assertEqual(result["text"], "[AGENTS.md]\nKeep stable.")
        target.write_text("-----BEGIN PRIVATE KEY-----\nplaceholder\n-----END PRIVATE KEY-----", encoding="utf-8")
        self.assertFalse(rules.snapshot(self.root)["text"])

    def test_snapshot_never_inverts_a_rule_by_cutting_off_the_exception(self):
        target = self.root / "AGENTS.md"
        target.write_text("Keep stable.\nAllow this only under a verified condition.", encoding="utf-8")
        result = rules.snapshot(self.root, budget=38)
        self.assertEqual(result["text"], "[AGENTS.md]\nKeep stable.")
        self.assertTrue(result["truncated"])
        target.write_text("Keep stable.\n" + "字"*rules.MAX_BYTES, encoding="utf-8")
        result = rules.snapshot(self.root)
        self.assertEqual(result["text"], "[AGENTS.md]\nKeep stable.")
        self.assertTrue(result["truncated"])

    def test_task_bridges_a_frozen_rule_snapshot_only_to_gemini(self):
        (self.root / "AGENTS.md").write_text(
            "Keep the public API stable.\n", encoding="utf-8")
        state = dict(empty(), display_path=str(self.root), rule_bridge=True)
        enqueue(state, "继续维护", "console")
        self.assertIn("Keep the public API stable.", str(shared(state)))
        self.assertIn("Keep the public API stable.", request(state, "a" * 16))
        codex = task_prompt(dict(state, mode="read", request="核对"))
        self.assertNotIn("Keep the public API stable.", codex)
        self.assertIn("工作区项目规则来自 AGENTS.md", codex)

        disabled = dict(empty(), display_path=str(self.root), rule_bridge=False)
        enqueue(disabled, "继续维护", "console")
        self.assertNotIn("Keep the public API stable.", request(disabled, "b" * 16))


if __name__ == "__main__":
    unittest.main()
