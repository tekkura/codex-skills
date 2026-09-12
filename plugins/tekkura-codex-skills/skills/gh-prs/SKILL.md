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

When given a PR URL or asked to process review feedback, skip the generic discovery commands above and build the approval review report first. Do not run `gh pr view`, `gh pr diff`, `gh api`, `git fetch`, `git status`, source reads, or any other PR inspection command before this helper unless the helper itself tells you to debug a specific artifact:

```bash
python3 <gh-prs-skill-dir>/scripts/review_pr_for_approval.py "<pr-url>"
```

When the user asks to `check again` after a completed PR review workflow, re-run the same helper for the same PR URL and produce a refreshed review/approval report. When the user asks to `cleanup` after a completed PR review workflow, remove the helper-created review artifacts with `cleanup_review_artifacts.py`; do not re-run review first unless the user asks.

Run the helper from the target repository checkout. If the PR head branch is already checked out in a registered worktree, the helper reuses that checkout without switching or resetting it. Otherwise it prepares a linked head-branch worktree through `multi-agent-worktrees/scripts/prepare_worktree.py`. If the exact PR base/head objects are missing locally, the helper may perform one targeted fetch from an existing matching remote; it must not clone, prune, add remotes, rewrite remote URLs, or create a detached/archive fallback.

The reused checkout must already be at the exact GitHub PR head SHA. Tracked changes or a SHA mismatch stop the helper; do not clean, reset, stash, switch, or discard anything automatically. Untracked-only dirt is recorded in the packet as a warning. Before validation or edits, assess whether those paths can affect the review or test results and ask the user before any cleanup. Helper artifacts under the review output directory are excluded from this assessment.

Run `print_approval_packet.py` on `approval_packet.json` before reading any generated artifact. Each refresh is built in a generation-specific staging directory and published behind an atomic completion marker. The printer rejects incomplete or generation-mismatched output; if it rejects the packet, do not read or use older artifacts. After it succeeds, read `approval_packet.md` and the helper-generated `pr.diff`. The packet is authoritative for pre-approval PR state: base/head refs and SHAs, review decision, unresolved inline threads, each reviewer's latest unresolved review-level change request, required check groups/counts, canonical full-diff artifact path, changed files, worktree ownership/dirty state, post-approval push/reply paths, and write categories. Do not run `gh pr checks`, `gh pr view`, or extra status/diff commands during the initial pre-approval review. Use `approval_packet.json` only for targeted fields the printer lacks. Keep `review_report.md`, `review_report.json`, and raw context artifacts for helper debugging only. The helper writes to `tmp/gh-prs/<owner>-<repo>-pr-<number>/`.

If the helper reports a sandbox, network, or permission failure while fetching GitHub data or preparing the PR worktree, retry the same helper command once with escalated execution. For any other helper failure, report it and stop the PR review. Do not inspect residual packets, build an archive/detached checkout, invoke nested `codex review`, or assemble a manual review fallback. Debug helper artifacts only when the user asks to diagnose the helper itself.

Before asking for approval, read the generated current-session review prompt and replace any packet field that says agent assessment is required by inspecting the exact reported PR worktree. Prefer packet-provided excerpts over shell pipelines. Avoid command chains, inline Python one-liners, custom JSON parsing snippets, and repeated `git status` unless debugging a concrete inconsistency; if checking repository state, label the directory as either the PR worktree or the main checkout. The approval prompt must contain concrete current-code assessments, current-session review findings, and proposed fixes or rationales, not helper placeholders.

## Default Meaning Of Review

When the user says `review <PR URL>`, `review PR #N`, `review the PR again`, `there are remaining issues`, or similar wording, treat it as a full existing-PR review workflow, not merely a textual code review.

Default workflow:

1. Run `python3 <gh-prs-skill-dir>/scripts/review_pr_for_approval.py` for the PR URL.
2. Run `python3 <gh-prs-skill-dir>/scripts/print_approval_packet.py` on `approval_packet.json`. Only after it validates the run, read `approval_packet.md`, `pr.diff`, and targeted JSON fields.
3. Produce the approval response from the report contract below.
4. Stop before edits and GitHub writes; ask for approval or discuss which proposed fixes to make.
5. After approval, make the approved changes.
6. Commit once per meaningful change.
7. Push to the PR head branch.
8. Reply to every approved unresolved target: reply in-thread for inline threads and post a top-level response linking each latest review-level change request. Use `#codex-reply` only for Codex/GitHub Actions authored targets; human reviewer responses omit it.
9. Report posted replies, the pushed commit, and any remaining checks or review state that still require a later workflow/user pass.
10. End by offering the next actions `check again` or `cleanup`. `check again` re-runs the review helper for the same PR. `cleanup` removes the helper-created worktree and artifacts with `cleanup_review_artifacts.py`.

If the report and current-session review find no unresolved valid inline or review-level issues, stop and say the PR looks good to merge, subject to required checks and repository policy.

Do not require the user to explicitly mention `#codex-reply`, unresolved threads, current-session review, or check state for this behavior. Those are default responsibilities of PR review.

## Existing PR Approval Response Contract

For a fresh existing-PR review, the user-facing response must be decision-ready and must contain:

1. Assessments of all unresolved inline threads, including exact comment URL, review comment author, file/line, current-code assessment, proposed fix or rationale, planned commit assignment, and draft in-thread response.
2. Assessments of every finding in each reviewer's latest `CHANGES_REQUESTED` review, including exact review URL, author, review commit, full body, current-code assessment, proposed fix or rationale, planned commit assignment, and draft linked top-level response.
3. Newly discovered findings from the current-session review of the generated workflow-equivalent prompt and exact PR worktree.
4. Proposed fixes grouped into meaningful commits.
5. Files, findings, and validation associated with each proposed commit.
6. Draft inline and review-level responses, using placeholder future commits such as `<Change 1 commit>`.
7. Exact base/head SHAs, current review decision, and required-check state.
8. Exact write categories that would follow approval, such as repo edits, commits, pushes, review-thread replies, top-level review responses, thread resolutions, or check reruns.
9. A direct request for the user to approve all items, approve selected items, or revise the proposal.

No file edits, commits, pushes, comments, thread resolutions, PR metadata writes, merges, closes, or check reruns may occur before that approval. If no valid unresolved or new issues exist, report that the PR looks mergeable, subject to remaining checks and review state.

Every unresolved inline review thread and latest review-level change request listed in the packet must have an assessment and draft response. A later decision-bearing review (`APPROVED`, `CHANGES_REQUESTED`, or `DISMISSED`) from the same author supersedes their earlier decision; a `COMMENTED` review does not. Keep superseded change requests as historical context but do not treat them as actionable. `Proposed commits: None` does not imply that required responses may be omitted.

Use this exact final-response shape for the approval prompt. Do not compress it into a normal review summary. Do not omit a section; write `None` when a section has no items.

```text
PR review is ready for approval. No writes have been performed.

PR state:
- Repository:
- PR:
- Base/head:
- Review decision:
- Required checks:

Unresolved inline thread assessments:
1. <file:line>
   - Comment URL:
   - Review comment author:
   - Current-code assessment:
   - Proposed fix or rationale:
   - Planned commit:
   - Draft inline response:

Unresolved review-level change request assessments:
1. <review ID or None>
   - Review URL:
   - Review author:
   - Review commit:
   - Review body:
   - Current-code assessment of every finding:
   - Proposed fixes or rationales:
   - Planned commit:
   - Draft linked top-level response:

New current-session review findings:
1. <finding or None>

Proposed commits:
1. <Change N>
   - Files:
   - Findings:
   - Validation:

Draft top-level responses:
1. <required linked response for each unresolved review-level change request, or None>

Write categories after approval:
- <exact category>

Approval request:
Approve all items, approve selected items, or revise the proposal.
```

The final response must replace every helper placeholder such as `Agent must inspect...`, `Planned response:`, or `<Change commit>` with concrete text, except future commit hashes must remain placeholders such as `<Change 1 commit>`. The `Base/head` and unresolved-thread `Comment URL` fields must contain exact SHAs and URLs from the report, not summaries or labels.

## Defaults And Confirmation

When the user omits fields, infer conservative defaults and confirm before writing.

- Title: infer from branch name, commits, or issue reference; ask if unclear.
- Body: summarize what changed, validation performed, and linked issues when discoverable.
- Base branch: default to the repository default branch unless branch naming, active issue context, or user wording points elsewhere.
- Head branch: default to the current branch.
- Draft state: default to draft when validation is incomplete or the user asks for a draft; otherwise ask if ambiguous.
- Labels, reviewers, assignees, projects, milestones: default to none unless explicitly requested or repo conventions clearly apply.

Confirmation must include the exact repository, head, base, title/body summary, draft/readiness state, metadata, and the precise write command or API action category.

## Current-Session Review Gate

Before `gh pr create`, before marking a draft PR ready, before any substantial pre-publication PR body update, and whenever the user asks to review an existing PR locally, reproduce the shared `codex-review` prompt locally and have the current Codex session perform that review. Do not invoke a nested `codex review` command and do not substitute a separate heuristic checklist as the primary review.

The local prompt must match the shared `tekkura/.github` workflow contract: shared policy from `tekkura/.github@main`, repo-local `AGENTS.md` and `docs/codex-review-policy.md` from the PR head when present, GitHub milestone context, the exact PR body, and the verified base/head diff range. Do not depend on repo-local prompt files.

Required current-session review workflow:

1. Finish or check out the candidate branch content to review. For new PRs, prefer committed candidate changes so the current session reviews the same content that will be pushed. For existing PRs, check out the PR head or otherwise ensure local `HEAD` matches the PR head SHA before reviewing.
2. Use the exact PR body for review. For new PRs, draft the body that will be passed to `gh pr create` or `gh pr edit` and write it to a temp file. For existing PRs, fetch the body with `gh pr view --json body` and write that exact body to a temp file.
3. Resolve the base branch, selected milestone title/description if any, shared policy source, and model.
   - Read the wrapper `.github/workflows/codex-review.yml` when present.
   - Use the wrapper `codex_model` value when explicit; otherwise use the shared workflow default `gpt-5.5`.
   - Use shared policy from `tekkura/.github@main`; locally the helper fetches `AGENTS.md` and `docs/pr-workflow.md` into the PR artifact directory.
   - For existing PRs, fetch milestone metadata with `gh pr view <number-or-url> --repo owner/repo --json milestone`.
   - For new PRs, use the milestone selected for `gh pr create`; if no milestone is selected, review without milestone context.
   - When a milestone is selected, write the GitHub milestone description to a temp file and pass that file to the prompt builder.
4. Build the local prompt:

```bash
python3 "$HOME/.codex/skills/gh-prs/scripts/build_local_codex_review_prompt.py" --pr-body-file /tmp/pr-body.md --base <base> --head HEAD --shared-agents-path tmp/gh-prs/<owner>-<repo>-pr-<number>/shared-policy/AGENTS.md --shared-pr-workflow-path tmp/gh-prs/<owner>-<repo>-pr-<number>/shared-policy/docs/pr-workflow.md [--milestone-title "<milestone-title>" --milestone-description-file /tmp/pr-milestone.md]
```

5. Read the generated prompt file and inspect the exact worktree. Treat this as the review prompt for the current Codex session.
6. Report any current-session review findings as blocking findings. Do not treat the PR as review-clean until the current session has inspected the generated prompt context and exact diff/worktree.
7. If findings exist, fix them before PR creation when implementation approval covers fixes. Otherwise report findings and stop before GitHub writes.
8. Re-run the helper and current-session review after fixes until no blocking findings remain or the user explicitly overrides.

Milestone context comes only from the GitHub milestone assigned to the PR. If no milestone is selected, review without milestone context. If a milestone is selected but its description is empty, include the milestone title and an empty description; do not search local docs for substitute requirements.

The PR body used by the current-session review must be the same body used for the GitHub write. If the body changes after review, re-run the gate.

## Existing PR Review Feedback

Default to the full existing-PR review workflow when the user asks to review a PR, address existing PR review feedback, inspect remaining issues, handle `CHANGES_REQUESTED`, process `codex-review`, use `#codex-reply`, handle unresolved threads, or inspect failed/cancelled checks. Do not stop at a fresh textual review unless the user explicitly asks for review-only behavior.

Workflow:

1. Build complete PR review context with `python3 <gh-prs-skill-dir>/scripts/review_pr_for_approval.py`.
   - Run `python3 <gh-prs-skill-dir>/scripts/print_approval_packet.py tmp/gh-prs/<owner>-<repo>-pr-<number>/approval_packet.json` before reading other artifacts.
   - After validation succeeds, read `approval_packet.md` for orientation.
   - Read `approval_packet.json` for targeted fields only when the printer lacks a specific field; avoid repeated ad hoc `jq` or Python parsing.
   - Use verbose report or raw context artifacts only when the packet lacks a needed detail or appears inconsistent.
2. Read target-repo review policy before deciding how to act:
   - Prefer `docs/codex-review-policy.md` when present.
   - Fall back to `AGENTS.md` only if the policy file is absent.
   - Use the PR milestone description as the only milestone-scoped review context.
   - Do not read local milestone, migration, or implementation-plan docs as PR requirements.
3. Identify actionable items from `approval_packet.json` fields: `unresolved_thread_assessments`, `unresolved_review_summary_assessments`, `current_session_review`, `proposed_commits`, and `write_categories_after_approval`. Treat every inline thread and latest review-level change request as requiring a concrete assessment and draft response. Treat superseded reviews in `non_actionable_top_level_targets` as historical context only.
4. Summarize all findings and proposed fixes according to the approval response contract, then wait for user approval before editing or writing to GitHub.
6. After approval, determine whether each item needs a repo diff or GitHub-side change.
7. Apply the response path below. Do not wait for `codex-reply`, do not resolve threads, and do not re-run `review_pr_for_approval.py` just to wait for asynchronous workflow state. A later full review run can consume the updated PR/thread/check state.
8. End the workflow by prompting the user to either `check again` or `cleanup`. Do not perform either action until the user selects it.

When repo changes are needed, commit directly to the PR head branch:

- Before editing, compare the current checkout `HEAD` to `approval_packet.pr_state.head_sha`.
- If the packet reports a reused checkout at the PR head commit and tracked files are clean, implement and commit there after assessing any recorded untracked files.
- If tracked files are dirty, stop and show the dirty paths. Never clean, reset, stash, or discard them without explicit user direction.
- If the current checkout is not at the PR head commit, continue with the existing helper workflow and use the prepared PR head-branch worktree for approved repo fixes.
- If validation uses Python bytecode compilation, set `PYTHONPYCACHEPREFIX=/tmp/codex-pycache` so no repo-local `__pycache__` cleanup is needed.
- Use exactly one pre-edit Git state check to confirm branch, HEAD, and clean state, and exactly one post-commit command to capture the full commit hash. Do not run routine post-edit `git diff`, repeated `git status`, or repeated `git rev-parse` commands unless debugging a concrete inconsistency.
- Push with the packet's shell-quoted `post_approval.push_command`; tooling may use `post_approval.push_args` directly. If sandboxed SSH fails, retry that same exact command with escalation. Do not suggest a persistent `git push` prefix rule because flags such as `--force` could be appended in future commands.
- Reference the fixing commit hash in each response.

## Response Paths

### Inline Review Threads

- Reply in-thread using `python3 <gh-prs-skill-dir>/scripts/post_review_reply.py`, not handwritten `gh api` calls and not normal PR comments.
- Every unresolved inline review thread listed in the approval packet must receive the approved in-thread response after approval, regardless of prior comments on that thread.
- Write reply body files under `approval_packet.post_approval.reply_body_dir`, not global `/tmp`, so cleanup removes them with the other review artifacts.
- Do not run `post_review_reply.py --help` during normal workflow; the required arguments are documented here and in the packet.
- Replies to Codex/GitHub Actions authored review comments should start exactly:

```text
#codex-reply
Fixed in <commit-hash>
```

- Replies to human reviewer comments must not include `#codex-reply`; use the same substantive response without the workflow trigger marker.
- Do not wait for `codex-reply` workflow verdicts and do not resolve threads in this skill. Post the approved replies and stop. A later full PR review run is responsible for consuming any workflow verdicts or changed thread state.

### Check Again Or Cleanup

- After approved commits are pushed and approved inline replies are posted, stop the active workflow and ask the user whether to `check again` or `cleanup`.
- For `check again`, run `python3 <gh-prs-skill-dir>/scripts/review_pr_for_approval.py "<same-pr-url>"` from the target repository checkout and produce the normal refreshed review/approval report.
- For `cleanup`, run `python3 <gh-prs-skill-dir>/scripts/cleanup_review_artifacts.py tmp/gh-prs/<owner>-<repo>-pr-<number>` from the target repository checkout.
- Cleanup must use the helper script. It removes helper-created linked worktrees but preserves reused user-owned worktrees.
- If cleanup reports a dirty review worktree, stop and show the dirty-path summary. Do not force-remove the worktree unless the user explicitly asks to discard those changes.

### GitHub-Side Fixes

- Update the PR description or other GitHub-side state directly after approval.
- If responding to a Codex/GitHub Actions review comment, reply in-thread with `#codex-reply`.
- If responding to a human review comment, reply in-thread without `#codex-reply`.
- If responding to a top-level issue comment, post a new PR comment linking the original comment URL and use `#codex-reply` only for Codex/GitHub Actions authored comments.

### Review-Summary Findings

- Review summaries such as `pullrequestreview-...` do not have a true thread target through the issue-comment API.
- For each reviewer, their latest decision-bearing review supersedes their earlier decision. Only a latest decision whose state is `CHANGES_REQUESTED` is an unresolved review-level target; `COMMENTED` reviews do not clear it, while superseded change requests remain non-actionable history.
- Assess every finding in each unresolved review-level body even when GitHub could not attach it inline or the review targets an older commit. Current code may justify marking individual findings fixed, invalid, or still actionable, but none may be silently omitted.
- After approval, post the approved top-level response with the original review URL. This is required because review summaries have no reply-thread endpoint; it is separate from any inline-thread replies.
- Do not post `#codex-review` by default. It triggers the issue-comment workflow path and does not satisfy cancelled or missing `pull_request_target` required checks.
- If `reviewDecision` remains `CHANGES_REQUESTED`, inspect both unresolved inline threads and latest review-level change requests. If neither remains, report that a successful new review or reviewer action is needed to supersede the stale aggregate decision.

## Post-Fix Check State Handling

- Treat review decision state, unresolved review threads, and required check contexts as separate gates.
- `#codex-review` is not the required-check remediation path and should not be used by default in agent-only workflows.
- Before approval, use the helper packet's review decision and required check groups/counts. Do not run live `gh pr checks` or `gh pr view` for initial review state.
- After approved fixes and review-thread replies, report the pushed commit/replies and stop unless the user explicitly asks for live check inspection. If live inspection is requested, use:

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
