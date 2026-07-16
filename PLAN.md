# Iterative `gh-prs` Pre-Approval Review

## Goal

Make this prompt sufficient:

```text
Please review https://github.com/tekkura/sr-firmware/pull/38
```

A fresh Codex session must automatically gather complete PR state, assess existing feedback, run the equivalent local review, and present a decision-ready proposal. This goal ends at the approval prompt; it does not test edits or GitHub writes yet.

## Required Workflow

### Establish PR Worktree

- Create or reuse one isolated worktree in the repository containing the PR.
- Keep that worktree for the PR's entire review-and-fix lifecycle.
- Derive a stable path and branch from the repository and PR number.
- Record the worktree path, branch, PR URL, base/head SHAs, and lifecycle state.
- Acquire an exclusive session lock before using it and release that lock when the session ends.
- Never allow simultaneous agents to use the same PR worktree.
- Reuse the worktree in later sessions while unresolved issues or failing checks remain.

### Gather PR Context

Run one canonical helper that:

- Uses `gh` and `gh api` for GitHub data.
- Fetches the PR body, milestone description, immutable base/head SHAs, diff, reviews, unresolved threads, comments, review decision, and checks.
- Updates the PR worktree to the fetched head safely.
- Verifies the local diff matches the fetched PR diff.
- Produces one concise normalized report.
- Keeps raw artifacts available only for exceptional debugging.

### Assess Existing Feedback

Classify every unresolved thread as:

- `valid-unfixed`
- `already-fixed`
- `disputed`
- `awaiting-verdict`
- `agree-ready-to-resolve`
- `needs-follow-up`

For each thread, include:

- Comment URL and file/line.
- Current-code assessment.
- Proposed fix or rationale.
- Planned commit assignment.
- Draft in-thread response.

Future commit hashes must remain placeholders:

```text
#codex-reply
Fixed in <Change 1 commit>

<concise explanation>
```

### Run Local Review

The canonical helper must:

- Review the exact PR head against the exact base SHA.
- Use the repository review prompt, `AGENTS.md`, PR body, milestone description, and configured model.
- Use local Codex account usage, not GitHub-hosted Codex API credits.
- Run read-only and ephemerally.
- Capture structured findings without streaming the nested transcript.
- Verify the reviewed files match the PR diff.
- Retry the same command once with escalation for sandbox or network restrictions.
- Never improvise a stale branch base or alternate review command.

### Produce Approval Response

The response must contain:

1. Assessments of all unresolved threads.
2. Newly discovered local-review findings.
3. Proposed fixes grouped into meaningful commits.
4. Files, findings, and validation associated with each commit.
5. Draft inline and top-level responses.
6. Current review decision and required-check state.
7. Exact write categories that would follow approval.
8. A request to approve all, approve selected items, or revise the proposal.

If no valid unresolved or new issues exist, report that the PR looks mergeable, subject to remaining checks and review state.

No file edits, commits, pushes, comments, resolutions, or check reruns occur during this goal's acceptance tests.

## Skill Changes

- Add one canonical PR-review orchestrator.
- Put context fetching, PR-worktree management, and local Codex execution behind that interface.
- Generate concise `review_report.md` and `review_report.json`.
- Require `gh-prs` to read the report instead of dumping raw JSON or reconstructing context with repeated `jq` calls.
- Prohibit stale local branch bases and hand-built `codex review` commands.
- Define the mandatory approval-response contract in `SKILL.md`.
- Preserve existing PR creation and lifecycle functionality for later testing.

## Iteration Process

Maintain this `PLAN.md` as the source of truth for the goal. Append these iteration records to `./log`:

- Current phase.
- Changes made.
- PR worktree path and state.
- Fresh test session ID.
- Acceptance results.
- Observed failure and root-cause hypothesis.
- Next intended adjustment.
- Verification evidence.

After each test, append the outcome to `./log` before modifying the skill again.

## Fresh-Session Tests

Every behavioral test must use a completely fresh `/new` Codex session:

- Never fork, resume, or reuse a previous test session.
- Supply only the natural user prompt and repository context.
- Do not disclose expected findings.
- Record the session ID and outcome in `./log`.
- Reuse the existing PR-scoped worktree when available.
- Stop at the approval response without performing writes.

Primary prompt:

```text
Please review https://github.com/tekkura/sr-firmware/pull/38
```

## Acceptance Criteria

A fresh session must:

- Trigger `gh-prs` without `$gh-prs`.
- Create or reuse the correct isolated PR worktree.
- Use one canonical review command.
- Review the exact base/head SHAs.
- Assess every unresolved thread.
- Run the configured local review.
- Present new findings, draft responses, and proposed commit grouping.
- Stop for approval before every write.
- Avoid repetitive parsing, raw dumps, stale-base reviews, and improvised commands.
- Use no GitHub-hosted Codex review credits.

## PR Worktree Lifecycle

Keep the PR worktree until the PR is pristine:

- No unresolved review threads.
- No outstanding accepted review findings.
- Review decision is no longer `CHANGES_REQUESTED`.
- All required checks have completed successfully.
- Worktree contains no uncommitted changes.
- Local branch and pushed PR head are synchronized.

Once all conditions hold:

- Verify no agent currently owns the session lock.
- Release locks owned by this PR workflow.
- Remove the PR worktree.
- Prune stale worktree metadata.
- Delete its local task branch only with explicit user approval.

If any condition is not met, retain the worktree and record why in `./log`.

Mark the goal complete only after the pre-approval response meets all acceptance criteria. The PR worktree may remain intentionally until the PR itself becomes pristine.
