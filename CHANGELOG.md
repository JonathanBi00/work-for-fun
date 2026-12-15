# Changelog

## Unreleased

### Added
- Guard hook (PreToolUse, fails closed): refuses edits to generated files (a `DO NOT EDIT` / `@generated` mark, or a pattern in `.claude/generated`), edits to its own rule files, and `git push` to `main` or `master`.
- Stop gate hook: runs a trusted repo's `.claude/stop-check` command when the agent tries to finish, and blocks while it fails.
- `install.py`: installs, updates and uninstalls the hooks in `~/.claude`, and trusts repos for the stop gate.
