#!/usr/bin/env python3
"""Guard: refuse edits to generated files and pushes to main.

Claude Code runs this before a tool call (PreToolUse). It sends a JSON object on stdin
(tool_name, tool_input, cwd, ...). To refuse the call this script prints

    {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": "..."}}

and Claude Code shows the reason to the agent instead of running the tool. Printing nothing
lets the call go ahead (through the normal permission rules).

What it refuses:
  - Edit / Write / MultiEdit / NotebookEdit on a generated file: one whose first lines carry a
    generated-code marker (`DO NOT EDIT`, `@generated`), or that matches a pattern in the
    repo's .claude/generated file. The fix belongs in the generator, not its output.
  - Edits to the rules themselves: .claude/stop-check, .claude/generated, and the installed
    hooks and trust list. The agent mustn't be able to loosen what governs it.
  - Bash commands that push to a protected branch (main, master): an explicit refspec, a
    plain `git push` while on one, `--all` and `--mirror`.

It fails closed. If the hook can't tell (input it can't read, a command it can't parse that
mentions git push, a branch it can't determine, a bug) it refuses: a wrong refusal costs a
retry, a wrong push to main can't be taken back. Tools it doesn't guard are let through
before anything that could fail, so a bug here can't block unrelated work.

Not covered: edits made through Bash (`sed -i`, `>`), which would need a shell parser this
hook doesn't have. That's a known gap, not a promise.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PROTECTED_BRANCHES = {"main", "master"}
MARKERS = ("DO NOT EDIT", "@generated")
MARKER_LINES = 5  # markers only count near the top, where generators put them
RULE_FILES = (".claude/stop-check", ".claude/generated")

# git options that take a value as the next word, before the subcommand / after `push`
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
PUSH_OPTS_WITH_VALUE = {"--repo", "-o", "--push-option", "--receive-pack", "--exec"}
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "\n"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
LOOKS_LIKE_PUSH = re.compile(r"\bgit\b.*\bpush\b", re.DOTALL)


class Unsure(Exception):
    """The hook can't tell whether the call is safe; refuse it."""


def home_dir() -> Path:
    """Where the installer put this tool: <claude dir>/work-for-fun."""
    override = os.environ.get("WORK_FOR_FUN_HOME")
    return Path(override) if override else Path.home() / ".claude" / "work-for-fun"


def git(cwd: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


# edits --------------------------------------------------------------------------------


def existing_parent(path: Path) -> Path:
    """The path itself, or its nearest ancestor that exists (Write can create new files)."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path if path.is_dir() else path.parent


def repo_root(path: Path) -> Path | None:
    r = git(str(existing_parent(path)), "rev-parse", "--show-toplevel")
    return Path(os.path.realpath(r.stdout.strip())) if r.returncode == 0 else None


def has_marker(path: Path) -> str | None:
    if not path.is_file():
        return None
    with path.open(encoding="utf-8", errors="replace") as fh:
        for _, line in zip(range(MARKER_LINES), fh):
            for marker in MARKERS:
                if marker in line:
                    return marker
    return None


def matches(rel: str, pattern: str) -> bool:
    """gitignore-ish: `name` matches a file or folder of that name anywhere, `dir/` matches
    everything under such a folder, a pattern with a slash matches from the repo root."""
    parts = rel.split("/")
    if pattern.endswith("/"):
        pattern = pattern.rstrip("/")
        dirs = parts[:-1]
        if "/" in pattern:
            return any(fnmatch.fnmatch("/".join(dirs[:i]), pattern) for i in range(1, len(dirs) + 1))
        return any(fnmatch.fnmatch(d, pattern) for d in dirs)
    if "/" in pattern:
        return fnmatch.fnmatch(rel, pattern.lstrip("/"))
    return any(fnmatch.fnmatch(p, pattern) for p in parts)


def generated_patterns(root: Path) -> list[str]:
    f = root / ".claude" / "generated"
    if not f.is_file():
        return []
    lines = (line.strip() for line in f.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def check_edit(event: dict) -> dict | None:
    tool_input = event.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not raw:
        raise Unsure(f"{event.get('tool_name')} call names no file")
    cwd = event.get("cwd") or os.getcwd()
    path = Path(os.path.realpath(os.path.join(cwd, raw)))

    own = Path(os.path.realpath(home_dir()))
    if path == own or own in path.parents:
        return deny(f"{raw} is part of the installed guard rails (trust list or hooks). "
                    "Only the person changes those, with install.py.")

    root = repo_root(path)
    rel = path.relative_to(root).as_posix() if root and root in [path, *path.parents] else None
    if rel in RULE_FILES:
        return deny(f"{rel} sets the rules the agent works under, so the agent can't change it. "
                    "If it's wrong, say why and let the person edit it.")

    marker = has_marker(path)
    if marker:
        return deny(f"{raw} is generated (it says `{marker}` near the top). Change the "
                    "generator or its input and regenerate, rather than editing the output.")
    if rel is not None:
        for pattern in generated_patterns(root):
            if matches(rel, pattern):
                return deny(f"{rel} is generated (matches `{pattern}` in .claude/generated). "
                            "Change the generator or its input and regenerate instead.")
    return None


# pushes -------------------------------------------------------------------------------


def segments(command: str) -> list[list[str]]:
    """The command split into simple commands (on ; && || | & ( ) and newlines)."""
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    out: list[list[str]] = [[]]
    for tok in lexer:  # raises ValueError on unbalanced quotes
        if tok in SEPARATORS:
            out.append([])
        else:
            out[-1].append(tok)
    return [s for s in out if s]


def git_index(words: list[str]) -> int | None:
    """Where `git` is in `[VAR=x ...] git ...`, or None if the command isn't git."""
    i = 0
    while i < len(words) and ASSIGNMENT.match(words[i]):
        i += 1
    if i < len(words) and os.path.basename(words[i]) in ("git", "git.exe"):
        return i
    return None


def go(where: str | None, path: str) -> str | None:
    """`cd path` from where; None means a folder this hook couldn't work out."""
    path = os.path.expanduser(path)
    if os.path.isabs(path):
        return path
    return None if where is None else os.path.join(where, path)


def git_push_args(words: list[str], cwd: str | None) -> tuple[str | None, list[str]] | None:
    """For `[VAR=x ...] git [opts] push ARGS`: (the directory git runs in, ARGS). Else None."""
    i = git_index(words)
    if i is None:
        return None
    i += 1
    where = cwd
    while i < len(words) and words[i].startswith("-"):
        opt = words[i]
        if opt in GIT_OPTS_WITH_VALUE:
            if i + 1 >= len(words):
                return None
            if opt == "-C":
                where = go(where, words[i + 1])
            i += 2
        else:
            i += 1
    if i < len(words) and words[i] == "push":
        return where, words[i + 1:]
    return None


def current_branch(where: str | None) -> str:
    if where is None:
        raise Unsure("couldn't tell which folder the push runs in")
    try:
        r = git(where, "symbolic-ref", "--quiet", "--short", "HEAD")
    except OSError:  # the folder doesn't exist (yet)
        raise Unsure(f"couldn't look at {where}") from None
    if r.returncode != 0 or not r.stdout.strip():
        raise Unsure(f"couldn't tell which branch is checked out in {where}")
    return r.stdout.strip()


def push_targets(where: str | None, args: list[str]) -> list[str]:
    """The branches a `git push ARGS` would update, as far as matters here."""
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--all", "--mirror", "--branches"):
            return ["(every branch)"]
        if a == "--":
            positional += args[i + 1:]
            break
        if a in PUSH_OPTS_WITH_VALUE:
            i += 2
            continue
        if not a.startswith("-"):
            positional.append(a)
        i += 1
    refspecs = positional[1:]  # the first is the remote
    if not refspecs:
        return [current_branch(where)]  # push.default simple/current: the checked-out branch
    targets = []
    for spec in refspecs:
        dest = spec.lstrip("+").split(":", 1)[-1]  # `src:dst` updates dst, `name` updates name
        if dest == "":
            raise Unsure(f"refspec `{spec}` has no destination")
        if dest in ("HEAD", "@"):
            dest = current_branch(where)
        targets.append(dest.removeprefix("refs/heads/"))
    return targets


def check_bash(event: dict) -> dict | None:
    command = (event.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        raise Unsure("Bash call has no command")
    cwd: str | None = event.get("cwd") or os.getcwd()
    hidden = Unsure("the command mentions git push in a way this hook can't follow "
                    "(`sh -c`, backticks, eval, a quoted string, ...)")
    try:
        parsed = segments(command)
    except ValueError:  # unbalanced quotes
        if LOOKS_LIKE_PUSH.search(command):
            raise hidden from None
        return None
    for words in parsed:
        if words[0] in ("cd", "pushd"):  # follow it, so `cd other && git push` checks other
            # `cd` alone or `cd -`: can't tell where that goes, so a later plain push is refused
            cwd = None if len(words) < 2 or words[1] == "-" else go(cwd, words[1])
            continue
        push = git_push_args(words, cwd)
        if push is None:
            # `git commit -m "git push"` is plain git; `sh -c "git push"` might push anything
            if git_index(words) is None and LOOKS_LIKE_PUSH.search(" ".join(words)):
                raise hidden
            continue
        for target in push_targets(*push):
            if target in PROTECTED_BRANCHES or target == "(every branch)":
                return deny(f"This would push to {target}, which the agent doesn't do. Push a "
                            "feature branch and open a pull request; the person merges.")
    return None


# entry point --------------------------------------------------------------------------


def decide(event: dict) -> dict | None:
    tool = event.get("tool_name")
    if tool in EDIT_TOOLS:
        return check_edit(event)
    if tool == "Bash":
        return check_bash(event)
    return None


def main() -> int:
    raw = sys.stdin.read()
    try:
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise Unsure("hook input isn't a JSON object")
        if event.get("tool_name") not in EDIT_TOOLS | {"Bash"}:
            return 0  # not ours to guard: let it through before anything can go wrong
        answer = decide(event)
    except Unsure as exc:
        answer = deny(f"guard: not sure this is safe, so refusing: {exc}. Run it in a plainer "
                      "form (for a push, `git push origin <feature-branch>`), or ask the person.")
    except Exception as exc:  # fail closed: see the module docstring
        print(f"guard: hook error, refusing the tool call: {exc!r}", file=sys.stderr)
        return 2  # exit 2 makes Claude Code block the call and show stderr to the agent
    if answer is not None:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
