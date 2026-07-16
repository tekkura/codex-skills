# Tekkura Codex Skills

Reusable Codex workflows maintained by Tekkura.

## Included skills

- `gh-prs`: create, review, update, and repair GitHub pull requests through `gh`.
- `gh-issues`: create, edit, and triage GitHub issues through `gh`.
- `multi-agent-worktrees`: coordinate concurrent agents with isolated branches, worktrees, and locks.

## Development

The plugin source is under `plugins/tekkura-codex-skills/`. During local development, link individual skill directories into a Codex user-skill directory so edits remain version controlled in this repository.

Use `PLAN.md` as the source of truth for the active `gh-prs` pre-approval review workflow work.
