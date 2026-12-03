#!/usr/bin/env python3
"""Stop gate: don't let the agent finish while the repo's check fails.

Claude Code runs this on the Stop event, when the agent is about to end its turn. It sends a
JSON object on stdin (session_id, cwd, stop_hook_active, ...). If this script prints
{"decision": "block", "reason": "..."}, Claude Code refuses the stop and shows the reason to
the agent, which then keeps working. Printing nothing lets the stop through.

The check only runs when all of these hold:
  1. cwd is inside a git repo, and that repo is listed in the trusted-repos file. A repo you
     clone can't make this hook run its code.
  2. The repo has a .claude/stop-check file naming the command (for example `task lint`).
  3. The working tree has changes. A turn that only answered a question isn't checked.

If the agent has already been blocked once (stop_hook_active) and the check fails again with
exactly the same output, the stop is let through: the agent isn't making progress, and
blocking forever would trap the session. The failure is still reported on stderr.

A bug in this hook lets the stop through (fail open). A gate that crashes must not trap the
session; the guard hooks that protect files fail closed instead.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_TIMEOUT = 300  # seconds; the hook's own timeout in settings.json must be longer
OUTPUT_LINES = 60  # how much of the check's output the agent sees


def home_dir() -> Path:
    """Where the installer put this tool: <claude dir>/work-for-fun."""
    override = os.environ.get("WORK_FOR_FUN_HOME")
    return Path(override) if override else Path.home() / ".claude" / "work-for-fun"


def normalise(path: str) -> str:
    """Compare paths the way the OS does. Also accepts Git Bash paths like /d/Code/x on Windows."""
    path = path.strip()
    if os.name == "nt":
        m = re.match(r"^/([a-zA-Z])(/.*)?$", path)
        if m:
            path = f"{m.group(1)}:{m.group(2) or '/'}"
    return os.path.normcase(os.path.realpath(path))


def git(cwd: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def repo_root(cwd: str) -> str | None:
    r = git(cwd, "rev-parse", "--show-toplevel")
    return r.stdout.strip() if r.returncode == 0 else None


def is_trusted(root: str) -> bool:
    f = home_dir() / "trusted-repos.txt"
    if not f.is_file():
        return False
    wanted = normalise(root)
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and normalise(line) == wanted:
            return True
    return False


def check_command(root: str) -> str | None:
    """The first non-blank, non-comment line of <repo>/.claude/stop-check."""
    f = Path(root) / ".claude" / "stop-check"
    if not f.is_file():
        return None
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return None


def has_changes(root: str) -> bool:
    r = git(root, "status", "--porcelain")
    return r.returncode == 0 and r.stdout.strip() != ""


def run_check(command: str, root: str, timeout: int) -> tuple[int, str]:
    """Runs the check with the system shell (cmd on Windows, sh elsewhere)."""
    try:
        r = subprocess.run(
            command, cwd=root, shell=True, capture_output=True, text=True,
            timeout=timeout, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return 124, f"(timed out after {timeout}s)"
    return r.returncode, (r.stdout + r.stderr).strip()


def tail(text: str, n: int = OUTPUT_LINES) -> str:
    lines = text.splitlines()
    if len(lines) <= n:
        return text
    return "\n".join([f"... ({len(lines) - n} earlier lines cut)", *lines[-n:]])


def state_file(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "unknown")
    return home_dir() / "state" / f"stop-gate-{safe}"


def decide(event: dict) -> dict | None:
    """Returns the hook's JSON answer, or None to let the stop through."""
    cwd = event.get("cwd") or os.getcwd()
    root = repo_root(cwd)
    if root is None or not is_trusted(root):
        return None
    command = check_command(root)
    if command is None or not has_changes(root):
        return None

    timeout = int(os.environ.get("WORK_FOR_FUN_STOP_TIMEOUT", DEFAULT_TIMEOUT))
    code, output = run_check(command, root, timeout)
    state = state_file(event.get("session_id", ""))
    if code == 0:
        state.unlink(missing_ok=True)
        return None

    fingerprint = hashlib.sha256(f"{code}\n{output}".encode()).hexdigest()
    previous = state.read_text(encoding="utf-8") if state.is_file() else ""
    if event.get("stop_hook_active") and previous == fingerprint:
        state.unlink(missing_ok=True)
        print(f"stop-gate: `{command}` still fails with the same output; letting the stop "
              "through so the session isn't stuck.", file=sys.stderr)
        return None
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(fingerprint, encoding="utf-8")

    return {
        "decision": "block",
        "reason": (
            f"The repo's stop check `{command}` failed (exit {code}). Fix the cause before "
            f"finishing; don't weaken the check.\n\n{tail(output)}"
        ),
    }


def main() -> int:
    try:
        event = json.load(sys.stdin)
        answer = decide(event)
    except Exception as exc:  # fail open: see the module docstring
        print(f"stop-gate: hook error, letting the stop through: {exc!r}", file=sys.stderr)
        return 0
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
