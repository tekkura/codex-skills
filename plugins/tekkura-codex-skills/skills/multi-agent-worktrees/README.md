# multi-agent-worktrees Workflow

Use this skill when you want Codex agents to work safely in the same Git repository without editing the same checkout or branch.

## User Interface

Common requests:

```text
worktree uart-live-output
Use an isolated worktree for this task
Set up a worktree for another agent
Clean up the stale worktree lock
Prepare a detached worktree at COMMIT
```

Codex should inspect the repository and propose the target branch/path before creating a new worktree unless the caller is another skill using the helper script with explicit arguments.

## Expected Workflow

For an interactive user request, Codex should:

1. Inspect the repository root, common Git directory, current branch, dirty state, existing worktrees, and similar branches.
2. Normalize the task name.
3. Propose a branch such as `codex/<task-name>` and a sibling worktree path.
4. Ask if the branch or path already exists or if a lock is active.
5. Create or switch to the isolated worktree.
6. Acquire branch and worktree locks under the repository common Git directory.
7. Report the active worktree path and branch.

For another skill or script, use:

```text
python3 <multi-agent-worktrees-skill-dir>/scripts/prepare_worktree.py --worktree <path> --commit <sha-or-ref> --task <task-name> [--mode detached|branch --branch <branch>]
```

The helper creates or reuses a linked Git worktree from the current repository. It does not clone, fetch, prune, add remotes, push, or edit tracked files.

## Modes

- `--mode detached`: read-only or review checkout at an exact commit.
- `--mode branch --branch <branch>`: writable task branch for implementation.

The requested commit must already exist in the source repository object database. Callers that need remote objects must fetch them before invoking the helper.

## Safety

- One task branch and one worktree per agent.
- Do not force-checkout a branch already checked out elsewhere.
- Do not remove active locks unless the user approves.
- If unexpected changes appear, stop and ask how to proceed.

## Dependencies

- `python3`
- `git` with worktree support

The helper uses only the Python standard library.
