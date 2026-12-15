"""install.py against a throwaway Claude config folder, never the real ~/.claude."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import install  # noqa: E402


def run(*argv: str) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        install.main(list(argv))
    return out.getvalue()


class InstallTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / ".claude"
        self.settings = self.dir / "settings.json"

    def read(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def stop_commands(self) -> list[str]:
        return [h["command"] for g in self.read().get("hooks", {}).get("Stop", []) for h in g["hooks"]]

    def test_fresh_install_copies_hooks_and_adds_the_entry(self) -> None:
        run("--claude-dir", str(self.dir))
        self.assertTrue((self.dir / "work-for-fun" / "hooks" / "stop_gate.py").is_file())
        [cmd] = self.stop_commands()
        self.assertIn("work-for-fun/hooks/stop_gate.py", cmd)
        self.assertNotIn("\\", cmd, "hook commands run in a shell: no backslashes")

    def test_guard_is_registered_for_the_tools_it_guards(self) -> None:
        run("--claude-dir", str(self.dir))
        self.assertTrue((self.dir / "work-for-fun" / "hooks" / "guard.py").is_file())
        [group] = self.read()["hooks"]["PreToolUse"]
        self.assertEqual(group["matcher"], "Edit|Write|MultiEdit|NotebookEdit|Bash")
        [hook] = group["hooks"]
        self.assertIn("work-for-fun/hooks/guard.py", hook["command"])
        self.assertNotIn("matcher", self.read()["hooks"]["Stop"][0], "Stop takes no matcher")

    def test_keeps_existing_settings_and_hooks(self) -> None:
        self.dir.mkdir()
        mine = {"hooks": [{"type": "command", "command": "echo mine"}]}
        self.settings.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [mine]}}))
        run("--claude-dir", str(self.dir))
        s = self.read()
        self.assertEqual(s["model"], "opus")
        self.assertEqual(s["hooks"]["Stop"][0], mine)
        self.assertEqual(len(s["hooks"]["Stop"]), 2)
        self.assertTrue(self.settings.with_name("settings.json.work-for-fun.bak").is_file())

    def test_running_twice_adds_no_duplicates(self) -> None:
        run("--claude-dir", str(self.dir))
        run("--claude-dir", str(self.dir))
        self.assertEqual(len(self.stop_commands()), 1)

    def test_uninstall_removes_only_ours(self) -> None:
        self.dir.mkdir()
        self.settings.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [
            {"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
        run("--claude-dir", str(self.dir))
        run("--claude-dir", str(self.dir), "--uninstall")
        s = self.read()
        self.assertEqual(s, {"model": "opus", "hooks": {"Stop": [
            {"hooks": [{"type": "command", "command": "echo mine"}]}]}})
        self.assertFalse((self.dir / "work-for-fun").exists())

    def test_uninstall_drops_the_empty_hooks_key(self) -> None:
        run("--claude-dir", str(self.dir))
        run("--claude-dir", str(self.dir), "--uninstall")
        self.assertEqual(self.read(), {})

    def test_dry_run_changes_nothing(self) -> None:
        out = run("--claude-dir", str(self.dir), "--dry-run")
        self.assertIn("would", out)
        self.assertFalse(self.dir.exists())

    def test_refuses_invalid_settings(self) -> None:
        self.dir.mkdir()
        self.settings.write_text("{ not json")
        with self.assertRaises(SystemExit) as ctx:
            run("--claude-dir", str(self.dir))
        self.assertIn("isn't valid JSON", str(ctx.exception.code))
        self.assertEqual(self.settings.read_text(), "{ not json")

    def test_trust_adds_the_repo_once(self) -> None:
        repo = self.dir.parent / "repo"
        (repo / ".git").mkdir(parents=True)
        run("--claude-dir", str(self.dir), "--trust", str(repo))
        out = run("--claude-dir", str(self.dir), "--trust", str(repo))
        self.assertIn("already trusted", out)
        lines = (self.dir / "work-for-fun" / "trusted-repos.txt").read_text().splitlines()
        self.assertEqual(lines, [repo.resolve().as_posix()])

    def test_trust_refuses_a_non_repo(self) -> None:
        with self.assertRaises(SystemExit):
            run("--claude-dir", str(self.dir), "--trust", str(self.dir.parent))


if __name__ == "__main__":
    unittest.main()
