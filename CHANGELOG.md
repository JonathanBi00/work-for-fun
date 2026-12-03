# Changelog

## Unreleased

### Added
- Stop gate hook: runs a trusted repo's `.claude/stop-check` command when the agent tries to finish, and blocks while it fails.
- `install.py`: installs, updates and uninstalls the hooks in `~/.claude`, and trusts repos for the stop gate.
