"""Runs hooks/stop_gate.py the way Claude Code does: a separate process, JSON on stdin."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "stop_gate.py"

# The repo's check: prints check-output.txt and exits with the code in check-exit.txt.
CHECK_SCRIPT = """\
import pathlib, sys
here = pathlib.Path(__file__).parent
here.joinpath("check-ran.marker").write_text("")  # proof the check ran
print(here.joinpath("check-output.txt").read_text())
sys.exit(int(here.joinpath("check-exit.txt").read_text()))
"""


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=cwd, check=True, capture_output=True)


class StopGateTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.home = base / "home"  # stands in for ~/.claude/work-for-fun
        self.home.mkdir()
        self.repo = base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "stop-check").write_text(
            f'# the repo\'s fast check\n"{sys.executable}" check.py\n')
        (self.repo / "check.py").write_text(CHECK_SCRIPT)
        self.set_check(0, "all good")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")

    # helpers ---------------------------------------------------------------------------

    def set_check(self, code: int, output: str) -> None:
        (self.repo / "check-exit.txt").write_text(str(code))
        (self.repo / "check-output.txt").write_text(output)

    def trust(self) -> None:
        (self.home / "trusted-repos.txt").write_text(f"# trusted\n{self.repo.as_posix()}\n")

    def make_change(self) -> None:
        (self.repo / "edited.txt").write_text("a change")

    def run_hook(self, stdin: str | None = None, active: bool = False) -> subprocess.CompletedProcess:
        event = {"session_id": "s1", "cwd": str(self.repo), "hook_event_name": "Stop",
                 "stop_hook_active": active}
        env = {**os.environ, "WORK_FOR_FUN_HOME": str(self.home)}
        return subprocess.run([sys.executable, str(HOOK)], input=stdin or json.dumps(event),
                              capture_output=True, text=True, env=env)

    def assert_allowed(self, r: subprocess.CompletedProcess) -> None:
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "", "expected the stop to be let through")

    def assert_blocked(self, r: subprocess.CompletedProcess) -> dict:
        self.assertEqual(r.returncode, 0, r.stderr)
        answer = json.loads(r.stdout)
        self.assertEqual(answer["decision"], "block")
        return answer

    # tests -----------------------------------------------------------------------------

    def test_failing_check_blocks_and_shows_output(self) -> None:
        self.trust()
        self.set_check(1, "lint: 3 problems")
        answer = self.assert_blocked(self.run_hook())
        self.assertIn("exit 1", answer["reason"])
        self.assertIn("lint: 3 problems", answer["reason"])

    def test_passing_check_allows(self) -> None:
        self.trust()
        self.make_change()
        self.assert_allowed(self.run_hook())

    def test_untrusted_repo_never_runs_its_check(self) -> None:
        self.set_check(1, "would block")
        self.assert_allowed(self.run_hook())
        self.assertFalse((self.repo / "check-ran.marker").exists(), "ran an untrusted repo's check")

    def test_repo_without_stop_check_allows(self) -> None:
        self.trust()
        (self.repo / ".claude" / "stop-check").unlink()
        self.set_check(1, "would block")
        self.assert_allowed(self.run_hook())

    def test_clean_tree_is_not_checked(self) -> None:
        self.trust()
        self.set_check(1, "would block")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "failing but committed")
        self.assert_allowed(self.run_hook())

    def test_outside_a_git_repo_allows(self) -> None:
        r = subprocess.run([sys.executable, str(HOOK)],
                           input=json.dumps({"session_id": "s1", "cwd": str(self.home)}),
                           capture_output=True, text=True,
                           env={**os.environ, "WORK_FOR_FUN_HOME": str(self.home)})
        self.assert_allowed(r)

    def test_same_failure_again_lets_the_stop_through(self) -> None:
        self.trust()
        self.set_check(1, "stuck")
        self.assert_blocked(self.run_hook())
        r = self.run_hook(active=True)
        self.assert_allowed(r)
        self.assertIn("still fails", r.stderr)

    def test_changed_failure_blocks_again(self) -> None:
        self.trust()
        self.set_check(1, "3 problems")
        self.assert_blocked(self.run_hook())
        self.set_check(1, "1 problem")  # the agent made progress, so keep it going
        self.assert_blocked(self.run_hook(active=True))

    def test_fixed_check_allows_after_a_block(self) -> None:
        self.trust()
        self.set_check(1, "broken")
        self.assert_blocked(self.run_hook())
        self.set_check(0, "fixed")
        self.assert_allowed(self.run_hook(active=True))

    def test_long_output_is_cut_to_the_end(self) -> None:
        self.trust()
        self.set_check(1, "\n".join(f"line {i}" for i in range(200)))
        reason = self.assert_blocked(self.run_hook())["reason"]
        self.assertIn("line 199", reason)
        self.assertNotIn("line 10\n", reason)
        self.assertIn("earlier lines cut", reason)

    def test_bad_input_fails_open(self) -> None:
        r = self.run_hook(stdin="not json")
        self.assert_allowed(r)
        self.assertIn("hook error", r.stderr)


if __name__ == "__main__":
    unittest.main()
