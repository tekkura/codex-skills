---
name: gh-prs
description: Manage GitHub pull requests through the gh CLI. Use when creating, editing, commenting on, locally reviewing, updating metadata for, changing draft/readiness state, updating branches, merging, rebasing, closing, or otherwise modifying PRs; when given a PR URL; when the user says to review a PR; when addressing review threads, unresolved comments, CHANGES_REQUESTED, failing or cancelled PR checks, codex-review findings, or #codex-reply workflow responses.
---

# GitHub PRs

## Core Rules

- Use `gh` as the only GitHub interface.
- This includes `gh api` when first-class `gh pr` commands do not expose the needed data.
- Do not use GitHub connector tools, browser sessions, direct HTTP clients, or alternate credentials unless the user explicitly overrides this.
- For every GitHub write command, pass `--repo owner/repo` explicitly.
- Ask for approval before every GitHub write operation.
- Prefer read-only `gh` discovery before asking the user questions.
- If `gh` fails due to auth or token scope, stop. Tell the user to exit the session, source the correct project fine-grained token, and resume. Do not try broader credentials.
- Remind the user when relevant that tokens are stored in `~/.config/github-tokens/` and configured in GitHub Settings -> Developer settings -> Fine-grained tokens.
- Do not browse the web for PR review context or upstream behavior unless the user explicitly asks for web research.

## Discovery

Before creating or modifying a PR, determine:

- Repository: `gh repo view --json owner,name`
- Current branch and base branch: `git branch --show-current`, `gh repo view --json defaultBranchRef`
- Existing PR for the branch: `gh pr status --repo owner/repo` or `gh pr view --repo owner/repo`
- Labels, milestones, reviewers, and project conventions when metadata is requested.

Do not assume the default branch is correct when the user names a target branch or issue.

When given a PR URL or asked to process review feedback, fetch complete PR context before forming conclusions:

```bash
python3 "$HOME/.codex/skills/gh-prs/scripts/fetch_pr_context.py" "<pr-url>"
```

Read `review_summary.md` and `review_summary.json` first. They contain the normalized PR metadata, checks, unresolved review threads, review-summary comments, detected `codex-review` items, and suggested next actions. Use the raw artifacts only when the summary is ambiguous or a fix requires exact source details. The helper writes to `tmp/gh-prs/<owner>-<repo>-pr-<number>/`.

## Default Meaning Of Review

When the user says `review <PR URL>`, `review PR #N`, `review the PR again`, `there are remaining issues`, or similar wording, treat it as a full existing-PR review workflow, not merely a textual code review.

Default workflow:

1. Read PR contents and fetched GitHub context.
2. Summarize the stance on all remaining unresolved review issues and propose fixes when applicable.
3. Run the local Codex review gate to find any additional issues according to the same rules as the shared `codex-review` workflow.
4. Stop before edits and GitHub writes; ask for approval or discuss which proposed fixes to make.
5. After approval, make the approved changes.
6. Commit once per meaningful change.
7. Push to the PR branch or approved fix branch.
8. For every unresolved inline review thread fixed, reply in-thread with `#codex-reply` and `Fixed in <commit>`, wait for the `codex-reply` verdict, and resolve threads that return `AGREE`.
9. Report remaining unresolved threads, review decision, and required check state.

If steps 1-3 find no unresolved review issues and no local-review issues, stop and say the PR looks good to merge, subject to required checks and repository policy.

Do not require the user to explicitly mention `#codex-reply`, unresolved threads, local review, or check state for this behavior. Those are default responsibilities of PR review.

## Defaults And Confirmation

When the user omits fields, infer conservative defaults and confirm before writing.

- Title: infer from branch name, commits, or issue reference; ask if unclear.
- Body: summarize what changed, validation performed, and linked issues when discoverable.
- Base branch: default to the repository default branch unless branch naming, active issue context, or user wording points elsewhere.
- Head branch: default to the current branch.
- Draft state: default to draft when validation is incomplete or the user asks for a draft; otherwise ask if ambiguous.
- Labels, reviewers, assignees, projects, milestones: default to none unless explicitly requested or repo conventions clearly apply.

Confirmation must include the exact repository, head, base, title/body summary, draft/readiness state, metadata, and the precise write command or API action category.

## Local Codex Review Gate

Before `gh pr create`, before marking a draft PR ready, before any substantial pre-publication PR body update, and whenever the user asks to review an existing PR locally, reproduce the shared `codex-review` prompt locally and run local Codex review. Do not substitute a separate heuristic checklist as the primary review.

Use this gate when the repo contains `.github/workflows/codex-review.yml` and `.github/codex/prompts/review.md`. If either is missing, run a clearly labeled best-effort local review and say it is not equivalent to the shared workflow.

Required local review workflow:

1. Finish or check out the candidate branch content to review. For new PRs, prefer committed candidate changes so `codex review --base <base>` reviews the same content that will be pushed. For existing PRs, check out the PR head or otherwise ensure local `HEAD` matches the PR head SHA before reviewing.
2. Use the exact PR body for review. For new PRs, draft the body that will be passed to `gh pr create` or `gh pr edit` and write it to a temp file. For existing PRs, fetch the body with `gh pr view --json body` and write that exact body to a temp file.
3. Resolve the base branch, selected milestone title/description if any, review prompt path, and model.
   - Read the wrapper `.github/workflows/codex-review.yml` when present.
   - Use its `review_prompt_path` value when explicit.
   - Use the wrapper `codex_model` value when explicit; otherwise use the shared workflow default `gpt-5.5`.
   - For existing PRs, fetch milestone metadata with `gh pr view <number-or-url> --repo owner/repo --json milestone`.
   - For new PRs, use the milestone selected for `gh pr create`; if no milestone is selected, review without milestone context.
   - When a milestone is selected, write the GitHub milestone description to a temp file and pass that file to the prompt builder.
4. Build the local prompt:

```bash
python3 "$HOME/.codex/skills/gh-prs/scripts/build_local_codex_review_prompt.py" --pr-body-file /tmp/pr-body.md --base <base> --head HEAD [--milestone-title "<milestone-title>" --milestone-description-file /tmp/pr-milestone.md]
```

5. Run local review:

```bash
codex -m <model> review --base <base> - < /tmp/codex-pr-review-prompt.md
```

6. Treat strict JSON `comments` from the review output as blocking findings. If output is not strict JSON, read it as review feedback and do not treat the PR as review-clean without user confirmation.
7. If findings exist, fix them before PR creation when implementation approval covers fixes. Otherwise report findings and stop before GitHub writes.
8. Re-run local review after fixes until no blocking findings remain or the user explicitly overrides.

Milestone context comes only from the GitHub milestone assigned to the PR. If no milestone is selected, review without milestone context. If a milestone is selected but its description is empty, include the milestone title and an empty description; do not search local docs for substitute requirements.

The PR body used by the local review must be the same body used for the GitHub write. If the body changes after review, re-run the gate.

## Existing PR Review Feedback

Default to the full existing-PR review workflow when the user asks to review a PR, address existing PR review feedback, inspect remaining issues, handle `CHANGES_REQUESTED`, process `codex-review`, use `#codex-reply`, handle unresolved threads, or inspect failed/cancelled checks. Do not stop at a fresh textual review unless the user explicitly asks for review-only behavior.

Workflow:

1. Fetch complete PR context with `scripts/fetch_pr_context.py`.
   - Read `review_summary.md` first for orientation.
   - Read `review_summary.json` for structured unresolved-thread IDs, comment IDs, verdicts, check groups, and suggested actions.
   - Avoid repeated ad hoc `jq` parsing of raw artifacts unless the summary lacks a needed detail.
2. Read target-repo review policy before deciding how to act:
   - Prefer `docs/codex-review-policy.md` when present.
   - Fall back to `AGENTS.md` only if the policy file is absent.
   - Use the PR milestone description as the only milestone-scoped review context.
   - Do not read local milestone, migration, or implementation-plan docs as PR requirements.
3. Identify actionable `codex-review` items from `review_summary.json` fields: `unresolved_codex_threads`, `review_summary_items`, and `suggested_actions`.
4. Run the local Codex review gate unless the user explicitly asked only to process existing GitHub comments.
5. Summarize all findings and proposed fixes, then wait for user approval before editing or writing to GitHub.
6. After approval, determine whether each item needs a repo diff or GitHub-side change.
7. Apply the response path below, then re-fetch context and inspect `reviewDecision`, unresolved threads, required checks, and head SHA.

When repo changes are needed, work on a safety branch, not the PR head branch:

- Check out the PR branch if needed.
- Derive or reuse `codex-fixes/<pr-head-branch>` from the latest PR head tip.
- Commit fixes on the safety branch and push that branch.
- Reference the fixing commit hash in each response.

## Response Paths

### Inline Review Threads

- Reply in-thread using the PR review comment reply API, not a normal PR comment.
- Any unresolved inline review thread from `review_threads.json` or `/pulls/{number}/comments` must receive an in-thread `#codex-reply` when fixed, even if the fix is a PR description/body change.
- Code-fix replies must start exactly:

```text
#codex-reply
Fixed in <commit-hash>
```

- After posting `#codex-reply`, wait for the `codex-reply` workflow verdict in the same thread.
- If the verdict is `AGREE`, resolve the review thread.
- If the verdict is `DISAGREE` or `NEEDS_INFO`, make another fix, commit and push it, then post another in-thread `#codex-reply` naming the new commit.
- Stop and request user intervention after more than two non-`AGREE` verdict cycles for the same thread.

### GitHub-Side Fixes

- Update the PR description or other GitHub-side state directly after approval.
- If responding to a review comment, reply in-thread with `#codex-reply`.
- If responding to a top-level issue comment, post a new PR comment linking the original comment URL and using the same `#codex-reply` body.

### Review-Summary Findings

- Review summaries such as `pullrequestreview-...` do not have a true thread target through the issue-comment API.
- If a review-summary finding required a repo diff, first commit and push the fix.
- Post a normal PR comment linking the review summary and explaining the fix. Include the exact commit hash.
- Do not post `#codex-review` by default. It triggers the issue-comment workflow path and does not satisfy cancelled or missing `pull_request_target` required checks.
- If `reviewDecision` remains `CHANGES_REQUESTED`, inspect unresolved review threads first. If none remain, report that a successful new Codex PR Review check or reviewer action is needed to supersede the stale review decision.

## Check State Handling

- Treat review decision state, unresolved review threads, and required check contexts as separate gates.
- `#codex-review` is not the required-check remediation path and should not be used by default in agent-only workflows.
- After fixes and review-thread replies, inspect:

```bash
gh pr view <number-or-url> --repo owner/repo --json reviewDecision,statusCheckRollup,headRefOid,url
```

- If required Codex check contexts are cancelled or failed, prefer rerunning the affected workflow run with `gh run rerun <run-id>` when available.
- If rerun is unavailable or does not create the required `pull_request_target` contexts, ask before using a no-op commit, amend, or other new push to trigger fresh required checks.
- Do not claim the PR is clear until required check contexts are successful and `reviewDecision` is no longer `CHANGES_REQUESTED`.

## Writing PRs

- Use `gh pr create`, `gh pr edit`, `gh pr comment`, `gh pr ready`, `gh pr close`, and `gh pr merge` where possible.
- Use `gh api` only for GitHub features not exposed by first-class `gh pr` flags.
- For nontrivial PR bodies or comments, write the content to a temp file and use `--body-file`.
- Do not merge, rebase, close, retarget, or update a PR branch without explicit approval for that exact operation.
- After a successful write, report the PR URL and the metadata or state that changed.

## Failure Handling

- Auth or permission failure: stop and request the correct fine-grained token workflow.
- If `gh pr edit` fails with a Projects Classic `projectCards` deprecation error, check `gh --version`. If `gh` is older than `2.82.1`, stop and tell the user to upgrade `gh`; do not automatically fall back to `gh api`.
- Missing metadata value: show discovered options and ask for the specific missing selection.
- Push required before PR creation: explain the branch and remote target, then ask before pushing.
- Existing PR found: ask whether to update the existing PR instead of creating a new one.
- If the local checkout is missing submodule contents or other dependencies, treat that as a checkout limitation. Do not browse upstream sources to compensate unless the user explicitly asks.

## References

- Read [references/github_api.md](references/github_api.md) when you need exact `gh api` patterns for review-thread replies, resolving threads, fetching unresolved threads, or rerunning checks.
