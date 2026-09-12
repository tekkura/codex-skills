# Tekkura Codex Skills

Reusable Codex workflows maintained by Tekkura.

## Included skills

- `gh-prs`: create, review, update, and repair GitHub pull requests through `gh`.
- `gh-issues`: create, edit, and triage GitHub issues through `gh`.
- `multi-agent-worktrees`: coordinate concurrent agents with isolated branches, worktrees, and locks.

Each skill has a user-facing workflow README:

- [`gh-prs`](plugins/tekkura-codex-skills/skills/gh-prs/README.md)
- [`gh-issues`](plugins/tekkura-codex-skills/skills/gh-issues/README.md)
- [`multi-agent-worktrees`](plugins/tekkura-codex-skills/skills/multi-agent-worktrees/README.md)

## Development

The plugin source is under `plugins/tekkura-codex-skills/`. During local development, link individual skill directories into a Codex user-skill directory so edits remain version controlled in this repository.

Use `PLAN.md` as the source of truth for the active `gh-prs` pre-approval review workflow work.

## Local Dependencies

The bundled helper scripts use only the Python standard library. There is no `requirements.txt` or pip install step for this repository.

Required tools:

- `python3` 3.10 or newer.
- `git`, with worktree support.
- GitHub CLI `gh`, authenticated with the project fine-grained token.
- SSH access to GitHub when pushing PR branch updates over SSH.

For `gh-prs` review workflows, the target repository checkout must already have a remote for the PR repository. The helper may perform one targeted fetch for missing base/head objects, but it does not clone repositories or add remotes.

## Codex Rules

Codex sandbox rules are local policy. Add only the entries you are comfortable running without an interactive approval prompt. The most common useful rules for this plugin are the exact helper entrypoints, not broad interpreters such as `python3`.

Example `~/.codex/rules/default.rules` entries:

```text
prefix_rule(pattern=["python3", "/media/HDD/included/code/tekkura/codex-skills/plugins/tekkura-codex-skills/skills/gh-prs/scripts/review_pr_for_approval.py"], decision="allow")
prefix_rule(pattern=["python3", "/media/HDD/included/code/tekkura/codex-skills/plugins/tekkura-codex-skills/skills/gh-prs/scripts/post_review_reply.py"], decision="allow")
prefix_rule(pattern=["python3", "/media/HDD/included/code/tekkura/codex-skills/plugins/tekkura-codex-skills/skills/gh-prs/scripts/cleanup_review_artifacts.py"], decision="allow")
prefix_rule(pattern=["python3", "/media/HDD/included/code/tekkura/codex-skills/plugins/tekkura-codex-skills/skills/gh-prs/scripts/print_approval_packet.py"], decision="allow")
prefix_rule(pattern=["python3", "/media/HDD/included/code/tekkura/codex-skills/plugins/tekkura-codex-skills/skills/multi-agent-worktrees/scripts/prepare_worktree.py"], decision="allow")
prefix_rule(pattern=["gh", "api"], decision="allow")
prefix_rule(pattern=["gh", "pr", "view"], decision="allow")
prefix_rule(pattern=["gh", "run", "list"], decision="allow")
prefix_rule(pattern=["gh", "run", "view"], decision="allow")
prefix_rule(pattern=["git", "switch"], decision="allow")
```

Notes:

- `review_pr_for_approval.py` fetches PR context through `gh`, reuses an exact existing PR-branch worktree or prepares a linked one, and publishes generation-validated review artifacts under the target repo's `tmp/gh-prs/`.
- `post_review_reply.py` posts GitHub inline review-thread replies. Keep this rule only if you want approved reply posts to run without another sandbox prompt.
- `cleanup_review_artifacts.py` removes helper-created review artifacts and their linked worktree with `git worktree remove`.
- Do not add a broad `git push` prefix rule. A future command could append flags such as `--force`; keep pushes interactive unless you have a narrower local policy.
- Do not add a broad `python3` rule. It would allow arbitrary Python scripts, not just this plugin's helpers.
