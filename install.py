#!/usr/bin/env python3
"""Install work-for-fun into Claude Code, or remove it.

    python3 install.py                  install (or update) into ~/.claude
    python3 install.py --dry-run        show what would change, change nothing
    python3 install.py --trust PATH     let the stop gate run checks in the repo at PATH
    python3 install.py --uninstall      remove the hooks and their settings entries

What it does:
  - copies hooks/ to <claude dir>/work-for-fun/hooks/
  - adds this tool's hook entries to <claude dir>/settings.json, leaving everything else in
    that file alone. Entries are recognised by their command path, so running the installer
    again replaces them instead of adding duplicates.
  - backs up settings.json to settings.json.work-for-fun.bak before changing it.

It refuses to touch a settings.json it can't parse: overwriting it would lose your settings.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
TOOL = "work-for-fun"
MARKER = f"{TOOL}/hooks/"  # every command we add contains this; nothing else should

# (event, tool matcher or None, hook script, timeout in seconds). The stop gate's own check
# timeout is 300s, so Claude Code's timeout for that hook is a little longer.
HOOKS = [
    ("Stop", None, "stop_gate.py", 330),
    ("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit|Bash", "guard.py", 10),
]


def python_command() -> str:
    """The interpreter running the installer, with forward slashes: hook commands run through
    a shell (Git Bash on Windows), where backslashes are escape characters."""
    return Path(sys.executable).as_posix()


def hook_entry(claude_dir: Path, matcher: str | None, script: str, timeout: int) -> dict:
    path = (claude_dir / TOOL / "hooks" / script).as_posix()
    entry: dict = {"matcher": matcher} if matcher else {}
    entry["hooks"] = [{"type": "command", "command": f'"{python_command()}" "{path}"', "timeout": timeout}]
    return entry


def is_ours(group: dict) -> bool:
    return any(MARKER in h.get("command", "") for h in group.get("hooks", []))


def without_ours(settings: dict) -> dict:
    """settings with every hook group this tool added removed (and empty events dropped)."""
    hooks = settings.get("hooks", {})
    cleaned = {}
    for event, groups in hooks.items():
        kept = [g for g in groups if not is_ours(g)]
        if kept:
            cleaned[event] = kept
    out = dict(settings)
    if cleaned:
        out["hooks"] = cleaned
    else:
        out.pop("hooks", None)
    return out


def with_ours(settings: dict, claude_dir: Path) -> dict:
    out = without_ours(settings)
    hooks = dict(out.get("hooks", {}))
    for event, matcher, script, timeout in HOOKS:
        hooks[event] = [*hooks.get(event, []), hook_entry(claude_dir, matcher, script, timeout)]
    out["hooks"] = hooks
    return out


def load_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        sys.exit(f"error: {path} isn't valid JSON ({exc}); fix it first, nothing was changed")
    if not isinstance(data, dict):
        sys.exit(f"error: {path} isn't a JSON object; nothing was changed")
    return data


def write_settings(path: Path, old: dict, new: dict, dry_run: bool) -> None:
    if new == old:
        print(f"settings: {path} already up to date")
        return
    if dry_run:
        print(f"settings: would update {path} to:\n{json.dumps(new, indent=2)}")
        return
    if path.exists():
        backup = path.with_name(path.name + f".{TOOL}.bak")
        shutil.copy2(path, backup)
        print(f"settings: backed up to {backup}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
    print(f"settings: updated {path}")


def install(claude_dir: Path, dry_run: bool) -> None:
    target = claude_dir / TOOL / "hooks"
    if dry_run:
        print(f"hooks: would copy {REPO / 'hooks'} to {target}")
    else:
        target.mkdir(parents=True, exist_ok=True)
        for f in (REPO / "hooks").glob("*.py"):
            shutil.copy2(f, target / f.name)
        print(f"hooks: copied to {target}")
    settings_path = claude_dir / "settings.json"
    old = load_settings(settings_path)
    write_settings(settings_path, old, with_ours(old, claude_dir), dry_run)


def uninstall(claude_dir: Path, dry_run: bool) -> None:
    settings_path = claude_dir / "settings.json"
    old = load_settings(settings_path)
    write_settings(settings_path, old, without_ours(old), dry_run)
    home = claude_dir / TOOL
    if not home.exists():
        return
    if dry_run:
        print(f"files: would remove {home}")
    else:
        shutil.rmtree(home)
        print(f"files: removed {home}")


def trust(claude_dir: Path, repo: str, dry_run: bool) -> None:
    root = Path(repo).resolve()
    if not (root / ".git").exists():
        sys.exit(f"error: {root} isn't the top of a git repo")
    f = claude_dir / TOOL / "trusted-repos.txt"
    existing = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    if root.as_posix() in existing:
        print(f"trust: {root} is already trusted")
        return
    if dry_run:
        print(f"trust: would add {root} to {f}")
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8") as fh:
        fh.write(root.as_posix() + "\n")
    print(f"trust: added {root} to {f}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--claude-dir", type=Path, default=Path.home() / ".claude",
                   help="Claude Code's config folder (default: ~/.claude)")
    p.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--uninstall", action="store_true", help="remove the hooks and their settings")
    g.add_argument("--trust", metavar="PATH", help="let the stop gate run checks in this repo")
    args = p.parse_args(argv)

    if args.uninstall:
        uninstall(args.claude_dir, args.dry_run)
    elif args.trust:
        trust(args.claude_dir, args.trust, args.dry_run)
    else:
        install(args.claude_dir, args.dry_run)


if __name__ == "__main__":
    main()
