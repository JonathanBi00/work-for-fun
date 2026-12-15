# work-for-fun

My own Claude Code setup, built one piece at a time to learn how agent guardrails work and why
they're designed the way they are.

The idea: the agent does the work, I make the decisions, and anything that must always happen
is enforced by code rather than asked for in a prompt.

## What's in it so far

| Piece | Kind | What it does |
|---|---|---|
| [`stop_gate`](hooks/stop_gate.py) | Stop hook | When the agent tries to finish, runs the repo's check (lint, tests) and refuses to stop while it fails |
| [`guard`](hooks/guard.py) | PreToolUse hook | Refuses edits to generated files and to its own rules, and pushes to `main`/`master` |
| [`install.py`](install.py) | Installer | Copies the hooks into `~/.claude` and adds them to `settings.json`, without touching anything else there |

## Install

Needs Python 3.10+ and git. Works on Windows (Git Bash), macOS and Linux.

```bash
git clone https://github.com/JonathanBi00/work-for-fun
cd work-for-fun
python3 install.py --dry-run          # see what it would change
python3 install.py                    # install, or update after a git pull
python3 install.py --uninstall        # remove it again
```

Restart Claude Code (or open `/hooks`) to pick up the change.

### Turn the stop gate on for a repo

The gate does nothing until you opt a repo in, in two steps:

1. **Trust the repo** (this machine only): `python3 install.py --trust /path/to/repo`
2. **Name its check** in the repo, in `.claude/stop-check`. Lines starting with `#` are ignored:

   ```
   # fast enough to run every time the agent stops
   task lint
   ```

The command runs from the repo root with the system shell (`cmd` on Windows, `sh` elsewhere),
so keep it to a plain command such as `task lint`, `npm test` or `make check`. It has 5 minutes
(`WORK_FOR_FUN_STOP_TIMEOUT` changes that).

### The guard

The guard is on everywhere as soon as it's installed: it only ever refuses things, so a repo
can't use it to run anything. It refuses:

- **Edits to generated files.** A file counts as generated if one of its first 5 lines says
  `DO NOT EDIT` or `@generated` (the usual marks generators leave), or if it matches a pattern
  in the repo's `.claude/generated`:

  ```
  # one pattern per line, gitignore-style; lines starting with # are ignored
  # a file with this name anywhere
  *.lock
  # everything under a dist folder
  dist/
  # from the repo root
  /docs/api/*
  ```

- **Edits to the rules themselves:** `.claude/stop-check`, `.claude/generated`, and the
  installed hooks and trust list in `~/.claude/work-for-fun/`. You change those yourself.
- **Pushes to `main` or `master`:** `git push origin main`, `HEAD:main`, `:main`, `--all`,
  `--mirror`, and a plain `git push` while one of them is checked out (it follows `cd` and
  `git -C`). Push a feature branch and open a pull request instead.

It covers the Edit, Write, MultiEdit and NotebookEdit tools and the `git push` commands it can
read. It doesn't parse shell edits (`sed -i`, `>`), and it doesn't stop the agent running
`install.py`; those are known gaps.

## How a hook works

Claude Code runs a hook as a separate program at a fixed point in the session: before a tool
call, after one, at session start, or when the agent tries to stop. It sends the hook a JSON
object on stdin describing what's happening, and reads the hook's answer from stdout.

```
agent: "I'm done"  ──▶  Claude Code  ──stdin JSON──▶  stop_gate.py
                                      ◀──stdout────  {"decision": "block", "reason": "lint failed: ..."}
agent sees the reason and keeps working
```

Printing nothing lets the stop through. The hook is registered in `~/.claude/settings.json`:

```json
{ "hooks": { "Stop": [ { "hooks": [ { "type": "command", "command": "python3 .../stop_gate.py", "timeout": 330 } ] } ] } }
```

## Design

The decisions behind it, and what each one protects against.

**Enforce with code, not text.** "Run the tests before you say you're done" in `CLAUDE.md` is a
request the model can forget. A Stop hook that runs them is a guarantee. Rules start as text;
when one gets broken twice, it becomes a hook or a test.

**Check evidence, not claims.** The gate runs the check itself and reads the exit code. It never
asks the agent whether things pass.

**Trust is opt-in.** A repo you clone could ship a `.claude/stop-check` that runs anything. The
gate only runs checks in repos listed in `~/.claude/work-for-fun/trusted-repos.txt`, a file
that lives on your machine, outside any repo.

**Don't trap the session.** A gate that blocks forever is worse than none. If the agent has
already been blocked (`stop_hook_active`) and the check fails again with exactly the same
output, it's stuck, so the stop is let through and the failure reported. Any change in the
output counts as progress and keeps the gate closed.

**Know which way to fail.** If the stop gate itself crashes, it lets the stop through (fail
open): a broken gate mustn't lock you in. The guard does the opposite and refuses when unsure
(fail closed): input it can't read, a push hidden in `sh -c` or backticks, a branch it can't
work out. A wrong refusal costs a retry; a wrong push to `main` can't be taken back. Which way
is right depends on what a mistake costs.

**Fail closed narrowly.** The guard lets through every tool it doesn't guard before doing
anything that could fail, so a bug in it blocks edits and pushes, not reading or searching.
And `git commit -m "then git push"` is plain git, so only commands that hide a push inside
something else (`sh -c`, `eval`, backticks, `echo "git push"`) count as unsure.

**Rules can only tighten without trust.** The stop gate runs a command named in the repo, so
the repo must be trusted first. The guard's `.claude/generated` can only add refusals, so any
repo may have one.

**The governed don't edit the rules.** The agent can't change the stop check, the generated
list or the trust list. Otherwise "the check fails" has an easy fix: weaken the check.

**Only check when something changed.** A turn that only answered a question has nothing to
verify, so the gate skips repos with a clean working tree.

**The installer never clobbers settings.** It recognises its own entries by their path, so
re-running it updates rather than duplicates, `--uninstall` removes only what it added, it
backs up `settings.json` first, and it refuses to touch a file it can't parse.

## Development

```bash
python3 -m unittest discover -s tests -v
```

The tests run each hook the way Claude Code does, as a separate process with JSON on stdin,
against throwaway git repos, and run the installer against a temporary folder, never your real
`~/.claude`. CI runs them on Linux, macOS and Windows.

## Roadmap

Built in small slices, each one shipped and used before the next:

1. ~~Stop gate and installer~~
2. ~~A guard hook that blocks edits to generated files and pushes to `main` (fail closed)~~
3. A read-only reviewer subagent that ends with PASS or BLOCK
4. A merge gate: `gh pr merge` only with a review label and green checks
5. An autonomy switch: how much the agent may do without asking
