---
name: multi-agent-worktrees
description: Coordinate multiple Codex agents working in one Git repository with isolated branches, Git worktrees, and lock directories. Use when the user requests parallel agents, uses a worktree command with a task name, asks to isolate work, or when a dirty worktree contains changes not made by the current agent.
---

# Multi-Agent Worktrees

## Goal

Keep concurrent Codex agents from editing the same checkout or branch. Use one task branch and one worktree per agent, with lightweight locks stored in the repository common Git directory.

## Initial Inspection

Before creating a worktree or editing in a possibly shared repo, inspect:

- Repository root: `git rev-parse --show-toplevel`
- Common Git directory: `git rev-parse --git-common-dir`
- Current branch: `git branch --show-current`
- Worktree state: `git status --short`
- Existing worktrees: `git worktree list --porcelain`
- Similar branch names: `git branch --list '*<task-fragment>*' --all`

If the directory is not a Git repository, ask before making changes.

## Isolation Rules

- Use one branch and one worktree per task or agent.
- Never let two agents edit the same filesystem worktree.
- Never intentionally put two agents on the same task branch.
- Prefer branch names like `codex/<task-name>`.
- Prefer sibling worktree paths like `<repo>-codex-<task-name>`.
- If the requested branch or a similar branch already exists, show it and ask before reusing or creating a new branch.
- If the current worktree is dirty with changes not made by the current agent, create or switch to an isolated worktree before editing, unless the user explicitly asks to work in place.

## Lock Protocol

Use lock directories under:

```text
$(git rev-parse --git-common-dir)/codex/locks/
```

Acquire locks before editing:

- Worktree lock: one lock per absolute worktree path.
- Branch lock: one lock per task branch.
- Use atomic `mkdir` to acquire each lock.
- Inside each lock, write metadata files for `pid`, `cwd`, `branch`, `task`, and `timestamp`.

If a lock already exists:

- If the recorded PID is alive, stop and ask the user how to proceed.
- If the PID is absent or stale, report the stale lock and ask before removing it, unless the user explicitly requested lock cleanup.
- If lock metadata is incomplete, treat it as active until the user confirms cleanup.

Release only locks owned by the current agent when the work is complete. Do not remove locks for other tasks without explicit user approval.

## Worktree Creation

When the user says `worktree <name>`, treat it as an instruction to create or switch to a worktree for that task.

Default workflow:

1. Inspect repository, branch, worktree, and lock state.
2. Normalize `<name>` into a safe task fragment.
3. Propose branch `codex/<name>` and sibling path `<repo>-codex-<name>`.
4. If branch and path are unused, create the branch and worktree from the current branch or clearly intended base.
5. Acquire branch and worktree locks before editing.
6. Report the active worktree path and branch.

Ask for the base branch when the current branch is not a sensible base or multiple plausible bases exist.

## Shared Helper

Use the bundled helper for repeatable worktree preparation when another skill or script needs a linked worktree:

```bash
python3 <multi-agent-worktrees-skill-dir>/scripts/prepare_worktree.py --worktree <path> --commit <sha-or-ref> --task <task-name> [--mode detached|branch --branch <branch>]
```

The helper must be run from the source repository. It creates or reuses a Git linked worktree from that repository; it does not clone, add remotes, rewrite remotes, fetch, prune, push, or edit tracked files. The target commit must already exist in the source repository object database. Callers that need remote objects must fetch them explicitly before invoking the helper.

Use `--mode detached` for read-only review checkouts at an exact commit. Use `--mode branch --branch <branch>` only when the task requires a writable task branch.

## Safety

- Do not use destructive Git commands unless the user explicitly requested or approved them.
- Do not force-checkout a branch already checked out in another worktree.
- Do not bypass Git's worktree protections with `--force` unless explicitly approved.
- If unexpected changes appear while working, stop immediately and ask the user how to proceed.
